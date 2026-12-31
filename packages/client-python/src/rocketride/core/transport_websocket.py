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
WebSocket Transport Implementation for Debug Adapter Protocol.

This module provides WebSocket transport for DAP communication between RocketRide
clients and servers. It handles WebSocket connections, message serialization,
and the DAP binary message format for efficient data transfer.

Key Features:
- Client and server WebSocket support
- Automatic message format detection (JSON text vs binary)
- DAP binary message format (JSON header + binary payload)
- Connection management with timeout handling
- Comprehensive error handling and recovery
- Protocol debugging and message tracing

This is used internally by the RocketRide client for server communication.
Most users won't interact with this directly - it's part of the underlying
transport infrastructure that enables reliable client-server communication.

Dependencies:
- websockets: Required for client connections (pip install websockets)
- fastapi: Required for server connections (pip install fastapi)

Usage (Internal):
    # Client connection
    transport = TransportWebSocket("ws://localhost:8080", auth="api_key")
    transport.bind(on_receive=handle_message)
    await transport.connect()

    # Send messages
    await transport.send({"command": "execute", "arguments": {...}})
"""

import json
import re
import asyncio
import weakref
from typing import Dict, Any, Union, Optional
from .constants import (
    CONST_DEFAULT_SERVICE,
    CONST_SOCKET_TIMEOUT,
    CONST_WS_CLOSE_TIMEOUT,
    CONST_WS_MAX_SIZE,
    CONST_WS_PING_INTERVAL,
    CONST_WS_PING_TIMEOUT,
    STREAM_EVENT,
)

# Optional dependency handling for websockets library
try:
    import websockets
    import websockets.exceptions
except ImportError:
    websockets = None

# Optional dependency handling for FastAPI
try:
    import fastapi
    from fastapi import WebSocket, WebSocketDisconnect
except ImportError:
    fastapi = None
    WebSocket = None
    WebSocketDisconnect = None

from .._json_numbers import dumps_json
from .redaction import traced
from .transport import MESSAGE_HANDLER_TRANSPORT, TransportBase


#: One JSON token, as the header scan reads them: a string, a bracket, a colon or comma, or a bare scalar.
#: A string with no closing quote ends at the end of the text (a lone backslash there included), so every
#: alternative that starts to match succeeds: no attempt fails after scanning ahead, and one pass over the
#: text is the whole cost, whatever quotes and backslashes it holds.
_JSON_TOKEN = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*(?:"|\\?\Z)|[\[\]{}:,]|[^\s\[\]{}:,"]+', re.DOTALL)

#: The most tokens the header scan reads before it gives up: a bound on the work one unreadable message costs
_HEADER_SCAN_TOKENS = 100_000

#: The most characters of a message the header scan reads: the members it looks for are top-level ones,
#: which a sender writes near the start, and past this the work a message costs is bounded however long it is
_HEADER_SCAN_CHARS = 1024 * 1024

#: What a request too deeply nested to read is answered with
_TOO_DEEP_MESSAGE = 'The request is nested too deeply to be read as JSON'

#: What the caller awaiting a response too deeply nested to read is failed with
_TOO_DEEP_RESPONSE_MESSAGE = 'The answer is nested too deeply to be read as JSON'


def _json_scalar(token: str) -> Any:
    """
    One scalar token's value (a string, number, true, false or null), or None when it is not one.

    Args:
        token: The token's text.

    Returns:
        The decoded value, or None.
    """
    try:
        return json.loads(token)
    except ValueError:
        return None


def _top_level_fields(text: str, names: tuple = ('type', 'seq', 'command')) -> Dict[str, Any]:
    """
    The scalar members ``names`` of a JSON object, read at its top level only, without parsing what it nests.

    ``json.loads`` recurses once per level and raises RecursionError for a document nested past the
    interpreter's limit, so a request that deep could not be told from noise. This scan keeps a depth
    count instead of a stack: it reads the members of the outermost object whose value is a string,
    number or literal, and steps over every nested value whatever its depth. It stops once every name
    is found, when the object ends, after ``_HEADER_SCAN_TOKENS`` tokens, or at the end of the first
    ``_HEADER_SCAN_CHARS`` characters; the tokenizer reads them in one pass (``_JSON_TOKEN``).

    Args:
        text: The message's JSON text.
        names: The member names to read.

    Returns:
        ``{name: value}`` for each name found at the top level with a scalar value; empty for text
        that is not a JSON object.
    """
    found: Dict[str, Any] = {}
    depth = 0
    # The member name just read at the top level, and whether its colon followed: the next scalar is its value
    key: Optional[str] = None
    awaiting_value = False
    # Only the first _HEADER_SCAN_CHARS characters are tokenized: a string cut there ends there
    for count, match in enumerate(_JSON_TOKEN.finditer(text, 0, _HEADER_SCAN_CHARS)):
        # Bounded work: a message too long to scan is left unanswered, as one that is not JSON is
        if count >= _HEADER_SCAN_TOKENS:
            break
        token = match.group()
        if token in ('{', '['):
            # A nested value is stepped over: no member of it is a top-level one
            depth += 1
            key, awaiting_value = None, False
        elif token in ('}', ']'):
            # The outermost object closing ends the scan
            depth -= 1
            if depth <= 0:
                break
        elif depth != 1:
            continue
        elif token == ':':
            awaiting_value = key is not None
        elif token == ',':
            key, awaiting_value = None, False
        elif awaiting_value:
            # A top-level member's scalar value: kept when its name is one asked for
            if key in names:
                found[key] = _json_scalar(token)
                if len(found) == len(names):
                    break
            key, awaiting_value = None, False
        else:
            # A member name (a string token); anything else in that place names nothing
            name = _json_scalar(token) if token.startswith('"') else None
            key = name if isinstance(name, str) else None
    return found


def _headers_keyword() -> str:
    """
    Return the websockets.connect keyword that carries extra handshake headers.

    Returns:
        str: ``additional_headers`` for websockets 14 and later, ``extra_headers`` before.
    """
    # websockets 14 replaced the legacy client and renamed the keyword
    major = int(websockets.__version__.split('.')[0])
    return 'additional_headers' if major >= 14 else 'extra_headers'


class TransportWebSocket(TransportBase):
    """
    WebSocket transport implementation for DAP protocol communication.

    Provides WebSocket-based communication between RocketRide clients and servers
    with support for both text and binary message formats. Handles connection
    management, message serialization, and error recovery.

    Key Capabilities:
    - WebSocket client connections using websockets library
    - WebSocket server connections using FastAPI WebSocket
    - Automatic message format detection and parsing
    - DAP binary message support for large data payloads
    - Connection timeout handling for reliability
    - Background message receiving for client connections
    - Blocking receive loop for server connections

    Message Formats Supported:
    - JSON text messages for commands and responses
    - Binary messages using DAP format (JSON header + newline + binary data)
    - Automatic format detection based on message content

    Disconnect / drain lifecycle
    ----------------------------
    Both paths (server via accept(), client via connect()) share the same
    two-phase shutdown driven by disconnect():

      Phase 1 — Drain:
        _draining is set to True. _receive_loop keeps calling recv() but
        silently discards incoming packets without creating new _message_tasks.
        disconnect() awaits all pending _message_tasks so in-flight handlers
        can finish sending their responses.

      Phase 2 — Close:
        Server path: disconnect() closes the socket directly, which unblocks
          recv() with ConnectionClosed. accept()'s finally handles teardown.
        Client path: disconnect() cancels _receive_task, which unblocks recv()
          with CancelledError. _run_receive_task()'s finally handles teardown.

    _receive_loop is intentionally free of cleanup logic — it simply loops and
    propagates exceptions. The caller (accept or _run_receive_task) owns cleanup.
    """

    def __init__(
        self,
        uri: str = CONST_DEFAULT_SERVICE,
        *,
        headers: Optional[Dict[str, str]] = None,
        max_size: int = CONST_WS_MAX_SIZE,
        max_queue: Optional[int] = None,
        **kwargs,
    ) -> None:
        """
        Initialize WebSocket transport.

        Args:
            uri: WebSocket URI for client connections (e.g., "http://localhost:8080")
            headers: Extra HTTP headers sent on the client handshake, e.g. ``Authorization``
            max_size: Largest message a client connection receives, in bytes; a larger one closes it (code 1009)
            max_queue: Messages a client connection holds before they are read; None for the websockets library's own
            **kwargs: Additional configuration including authentication
        """
        super().__init__()

        self._websocket: Union[object, None] = None
        self._receive_task = None
        self._uri = uri
        self._headers = headers
        self._max_size = max_size
        self._max_queue = max_queue
        self._message_tasks: set = set()
        self._draining: bool = False
        self._disconnect_reason: Optional[str] = None
        self._disconnect_has_error: bool = False

    def get_connection_info(self) -> Optional[str]:
        """Return connection info for the "connected" callback (URI)."""
        return self._uri

    def set_uri(self, uri: str) -> None:
        """Update connection URI. Takes effect on the next connect()."""
        self._uri = uri

    def _on_message_task_done(self, task: asyncio.Task) -> None:
        """Handle completion of a message processing task."""
        self._message_tasks.discard(task)

    def _is_fastapi_websocket(self) -> bool:
        """
        Check if current websocket is a FastAPI WebSocket instance.

        Returns:
            bool: True if using FastAPI WebSocket, False if using websockets library
        """
        if not fastapi or WebSocket is None:
            return False
        return isinstance(self._websocket, WebSocket)

    async def _close_websocket(self) -> None:
        """
        Close the underlying WebSocket and null _websocket.

        Does not notify the application — call _cleanup() for that.
        Safe to call multiple times.
        """
        ws = self._websocket
        if ws:
            self._websocket = None
            try:
                # websockets.connect() uses close_timeout=CONST_WS_CLOSE_TIMEOUT
                # so its own close handshake finishes cleanly first; the outer
                # bound protects any socket whose close() does not self-bound.
                await asyncio.wait_for(ws.close(), timeout=CONST_WS_CLOSE_TIMEOUT + 0.5)
            except Exception:
                transport = getattr(ws, 'transport', None)
                if transport is not None:
                    try:
                        transport.abort()
                    except Exception:
                        pass

    async def _drain_message_tasks(self) -> None:
        """
        Wait for all pending message tasks to complete.

        Called during disconnect() after _draining is set, so no new tasks
        will be added while we wait. Allows in-flight handlers to finish
        sending their responses before the socket is closed.

        Excludes any task whose await-chain transitively reaches this drain
        task itself. Including such a task in the gather would form a cycle
        (X awaits us, we await a gather containing X) which asyncio's cancel
        propagation recurses on until RecursionError fires.
        """
        me = asyncio.current_task()

        def awaits_me(t: asyncio.Task) -> bool:
            seen: set = set()
            cur = t
            while cur is not None and id(cur) not in seen:
                seen.add(id(cur))
                if cur is me:
                    return True
                waiter = getattr(cur, '_fut_waiter', None)
                cur = waiter if isinstance(waiter, asyncio.Task) else None
            return False

        pending = [t for t in self._message_tasks if not t.done() and not awaits_me(t)]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _receive_data(self, data: Union[str, bytes]) -> None:
        """
        Process raw WebSocket data into structured messages.

        Handles both JSON text messages and DAP binary format messages.
        Binary messages use format: JSON header + newline + binary payload.

        Args:
            data: Raw message data from WebSocket
        """
        # This coroutine IS the message task, so setting the variable here puts it in that task's
        # own context -- and any task a handler starts from here inherits it. That is what lets
        # wait_for_drain tell a delegated attach (`await asyncio.create_task(client.attach())`
        # inside an event handler) from an independent caller: the child is not in _message_tasks,
        # so without this it would wait for a drain that is waiting for its parent.
        # Store a weakref so asyncio Context copies captured by long-lived
        # TimerHandles do not pin closed transports (or TaskData -> TaskEngine).
        MESSAGE_HANDLER_TRANSPORT.set(weakref.ref(self))
        # Set once the message is parsed: a RecursionError before that is the parse's own (see below)
        json_message = None
        try:
            if not self._connected:
                return

            if isinstance(data, str):
                # JSON text message
                json_message = json.loads(data)
                await super()._transport_receive(json_message)

            elif isinstance(data, bytes):
                # Binary message - look for JSON header separator
                newline_pos = data.find(b'\n')

                if newline_pos == -1:
                    # No separator - treat as JSON text
                    json_message = json.loads(data.decode('utf-8'))
                    await super()._transport_receive(json_message)
                else:
                    # DAP binary format: JSON header + newline + binary data
                    json_header = data[:newline_pos]

                    # Parse JSON header
                    json_message = json.loads(json_header.decode('utf-8'))

                    # A stream frame's data goes on as a view of the message, never a copy of it:
                    # a write_stream event (its fields, DAP's way, are in ``body``) and the
                    # acknowledged write of a stream (it names its ``streamSeq``). Any other
                    # message's data is cut out of it, as before
                    holder = 'body' if json_message.get('event') == STREAM_EVENT else 'arguments'
                    if holder not in json_message:
                        json_message[holder] = {}
                    if holder == 'body' or 'streamSeq' in json_message[holder]:
                        binary_data = memoryview(data)[newline_pos + 1 :]
                    else:
                        binary_data = data[newline_pos + 1 :]

                    # Add binary data to the message's arguments (a stream event's body)
                    json_message[holder]['data'] = binary_data
                    await super()._transport_receive(json_message)

        except asyncio.CancelledError:
            # Task cancellation during disconnect is expected
            pass
        except RecursionError as e:
            # json.loads raises RecursionError, not ValueError, for a document nested past the interpreter's
            # limit. Valid JSON from a parser with no such limit arrives this way: a request among it waits for
            # its answer and gets one, and a response among it fails the request it answers. A RecursionError
            # after the parse is an error like any other
            if json_message is None and self._connected:
                await self._answer_too_deep(data)
            elif self._connected:
                self._debug_message(f'Error processing WebSocket message: {e}')
        except Exception as e:
            # Only log errors if still connected
            if self._connected:
                self._debug_message(f'Error processing WebSocket message: {e}')

            return

    async def _answer_too_deep(self, data: Union[str, bytes]) -> None:
        """
        Settle a message too deeply nested for ``json.loads`` with a failed response, so no caller waits on it.

        The message is read at its top level only (``_top_level_fields``). A request with a numeric ``seq``
        is answered over the socket with a failed response naming its seq and command. A response with an
        integer ``request_seq`` is replaced by a failed response for that request_seq, delivered on the
        normal receive path, so the request awaiting it fails instead of waiting forever. Any other message
        (an event, or one naming no such number) is owed nothing and is dropped, as text that is not JSON is.

        Args:
            data: The message as it arrived: JSON text, or a binary frame whose JSON header ends at its
                first newline.
        """
        # The JSON part: a binary frame's header ends at its first newline
        if isinstance(data, bytes):
            try:
                text = data.split(b'\n', 1)[0].decode('utf-8')
            except UnicodeDecodeError:
                self._debug_message('Dropped a WebSocket message nested too deeply to read')
                return
        else:
            text = data

        # The top-level header: a request names its seq, a response the request_seq it answers
        header = _top_level_fields(text, ('type', 'seq', 'request_seq', 'command'))
        command = header.get('command')

        # A response: the request awaiting it here is failed through the receive path every response takes
        if header.get('type') == 'response':
            request_seq = header.get('request_seq')
            if isinstance(request_seq, bool) or not isinstance(request_seq, int):
                self._debug_message('Dropped a WebSocket message nested too deeply to read')
                return
            self._debug_message(f'Failed request {request_seq}: its response is nested too deeply to read')
            try:
                await super()._transport_receive(
                    {
                        'type': 'response',
                        'seq': 0,
                        'request_seq': request_seq,
                        'command': command if isinstance(command, str) else '',
                        'success': False,
                        'message': _TOO_DEEP_RESPONSE_MESSAGE,
                    }
                )
            except Exception as e:
                # A handler failing on it is logged like any failure of a message task, never raised out of it
                self._debug_message(f'Error delivering a WebSocket response nested too deeply: {e}')
            return

        # Only a request with a numeric seq has a caller waiting for an answer
        seq = header.get('seq')
        if header.get('type') != 'request' or isinstance(seq, bool) or not isinstance(seq, int):
            self._debug_message('Dropped a WebSocket message nested too deeply to read')
            return

        # A DAP error response. Its own seq is 0: the transport keeps no message counter, and a caller
        # matches a response by request_seq alone
        self._debug_message(f'Refused request {seq}: nested too deeply to read')
        try:
            await self.send(
                {
                    'type': 'response',
                    'seq': 0,
                    'request_seq': seq,
                    'command': command if isinstance(command, str) else '',
                    'success': False,
                    'message': _TOO_DEEP_MESSAGE,
                }
            )
        except Exception as e:
            # A socket closing meanwhile: logged like any failure of a message task, never raised out of it
            self._debug_message(f'Error answering a WebSocket message nested too deeply: {e}')

    async def _receive_loop(self) -> None:
        """
        Message receiving loop. Purely reads and dispatches — no cleanup.

        Loops until the socket is closed or an exception is raised.
        While _draining is True, incoming packets are consumed but discarded
        so recv() does not block disconnect() from closing the socket.

        Exceptions propagate to the caller (accept or _run_receive_task)
        which owns cleanup; on the way out it reports ``on_closing``.
        """
        message = None
        data = None
        task = None
        try:
            while self._connected:
                # Release references to the previous frame before suspending on the next read
                message = None
                data = None
                task = None
                ws = self._websocket
                if ws is None:
                    break
                if self._is_fastapi_websocket():
                    # FastAPI WebSocket receiving
                    message = await ws.receive()

                    if message['type'] == 'websocket.disconnect':
                        if fastapi and WebSocketDisconnect:
                            raise WebSocketDisconnect('Connection closed')
                        else:
                            raise ConnectionError('Connection closed')

                    elif message['type'] == 'websocket.ping':
                        await ws.pong(message.get('bytes', b''))
                        self._debug_message('Responded to client ping')
                        continue

                    elif message['type'] == 'websocket.pong':
                        self._debug_message('Received pong from client')
                        continue

                    elif message['type'] == 'websocket.receive':
                        if 'text' in message:
                            data = message['text']
                        elif 'bytes' in message:
                            data = message['bytes']
                        else:
                            continue
                    else:
                        continue
                    message = None

                else:
                    # websockets library receiving
                    data = await ws.recv()

                # While draining, discard incoming packets — don't create new tasks
                if self._draining:
                    continue

                # Dispatch each message in its own task for concurrent processing
                task = asyncio.create_task(self._receive_data(data))
                data = None
                self._message_tasks.add(task)
                task.add_done_callback(self._on_message_task_done)
                task = None
                await self._before_next_message()
        finally:
            message = None
            data = None
            task = None
            # Before the caller drains in-flight handlers, which can take as long as they run
            await self._transport_closing()

    async def _before_next_message(self) -> None:
        """Hold the next message back, for a transport that bounds what its peer sends; by default nothing waits."""

    async def _run_receive_task(self) -> None:
        """
        Client-side receive task wrapper.

        Runs _receive_loop and owns cleanup when it exits — whether normally,
        via CancelledError (from disconnect()), or from an unexpected exception.
        """
        reason = 'Connection closed'
        has_error = False
        try:
            await self._receive_loop()

        except asyncio.CancelledError:
            # disconnect() cancelled us after draining
            reason = 'Disconnected by request'
            has_error = False

        except Exception as e:
            if (
                websockets
                and hasattr(websockets.exceptions, 'ConnectionClosed')
                and isinstance(e, websockets.exceptions.ConnectionClosed)
            ):
                reason = 'Connection closed'
                has_error = False
            elif isinstance(e, (ConnectionResetError, ConnectionAbortedError)):
                reason = f'Connection error: {e}'
                has_error = True
            else:
                reason = f'Unexpected error: {e}'
                has_error = True

        finally:
            if self._disconnect_reason is not None:
                reason = self._disconnect_reason
                has_error = self._disconnect_has_error
            self._connected = False
            self._draining = False
            self._disconnect_reason = None
            self._disconnect_has_error = False
            await self._drain_message_tasks()
            await self._close_websocket()
            await self._transport_disconnected(reason, has_error)

    async def connect(self, timeout: Optional[float] = None) -> None:
        """
        Connect to WebSocket server and start receiving messages.

        Establishes WebSocket connection using websockets library and starts
        a background receive task for continuous communication.

        Args:
            timeout: Optional connection timeout in milliseconds. Falls back to
                CONST_SOCKET_TIMEOUT (seconds) when not provided.

        Raises:
            ImportError: If websockets library not installed
            ConnectionError: If connection fails
            ValueError: If URI is invalid
        """
        if not websockets:
            error_msg = 'websockets library required for client connections. Install: pip install websockets'
            self._debug_message(error_msg)
            await self._transport_disconnected(error_msg, has_error=True)
            raise ImportError(error_msg)

        try:
            self._debug_message(f'Connecting to WebSocket server at {self._uri}')

            # Convert ms to seconds for websockets library, or use default
            effective_open_timeout = timeout / 1000.0 if timeout is not None else CONST_SOCKET_TIMEOUT

            # Only callers that set headers pass the keyword
            header_kwargs = {_headers_keyword(): self._headers} if self._headers else {}
            # None would mean no limit to the library, so its own default is left alone
            queue_kwargs = {} if self._max_queue is None else {'max_queue': self._max_queue}

            # Auth rides the first DAP message unless the caller set handshake headers
            self._websocket = await websockets.connect(
                self._uri,
                ping_interval=CONST_WS_PING_INTERVAL,
                ping_timeout=CONST_WS_PING_TIMEOUT,
                close_timeout=CONST_WS_CLOSE_TIMEOUT,
                open_timeout=effective_open_timeout,
                max_size=self._max_size,  # by default the server's own limit, so no answer it may send is refused
                compression=None,
                **queue_kwargs,
                **header_kwargs,
            )

            self._connected = True
            self._draining = False
            self._disconnect_reason = None
            self._disconnect_has_error = False
            self._debug_message(f'Successfully connected to {self._uri}')

            # Start background receive task — _run_receive_task owns its cleanup
            self._receive_task = asyncio.create_task(self._run_receive_task())
            self._debug_message('Started background message receiving')

        except Exception as e:
            self._debug_message(f'Failed to connect to {self._uri}: {e}')
            self._connected = False

            # Cancel receive task if it was started before the exception
            if self._receive_task and not self._receive_task.done():
                self._receive_task.cancel()
                try:
                    await self._receive_task
                except Exception:
                    pass
            self._receive_task = None

            await self._close_websocket()
            await self._transport_disconnected(f'{e}', has_error=True)
            raise ConnectionError(f'{e}')

    async def accept(self, websocket) -> None:
        """
        Accept incoming WebSocket connection and start receiving messages.

        Accepts a FastAPI WebSocket connection and blocks until the connection
        closes. Owns cleanup for the server-side path.

        Args:
            websocket: FastAPI WebSocket instance

        Raises:
            ImportError: If FastAPI not installed
            ValueError: If websocket is invalid
            ConnectionError: If accepting fails
        """
        if not fastapi:
            error_msg = 'FastAPI required for server connections. Install: pip install fastapi'
            self._debug_message(error_msg)
            await self._transport_disconnected(error_msg, has_error=True)
            raise ImportError(error_msg)

        if not isinstance(websocket, WebSocket):
            error_msg = 'WebSocket transport requires FastAPI WebSocket instance'
            self._debug_message(error_msg)
            raise ValueError(error_msg)

        reason = 'Connection closed'
        has_error = False
        try:
            await websocket.accept()
            self._websocket = websocket
            self._connected = True
            self._draining = False
            self._disconnect_reason = None
            self._disconnect_has_error = False

            client_info = (
                f'ws://{websocket.client.host}:{websocket.client.port}' if websocket.client else 'ws://unknown'
            )
            await self._transport_connected(client_info)

            # Block in receive loop — propagates exceptions for us to handle below
            await self._receive_loop()

        except Exception as e:
            if fastapi and WebSocketDisconnect and isinstance(e, WebSocketDisconnect):
                reason = 'Connection closed'
                has_error = False
            elif isinstance(e, (ConnectionResetError, ConnectionAbortedError)):
                reason = f'Connection error: {e}'
                has_error = True
            else:
                reason = f'Accept error: {e}'
                has_error = True

        finally:
            # _receive_loop has exited — socket is already closed (disconnect()
            # closed it) or needs closing now (peer disconnect / error).
            # Await any in-flight message tasks so they can finish sending
            # responses before we tear down and notify disconnection.
            if self._disconnect_reason is not None:
                reason = self._disconnect_reason
                has_error = self._disconnect_has_error
            self._connected = False
            self._draining = False
            self._disconnect_reason = None
            self._disconnect_has_error = False
            await self._drain_message_tasks()
            await self._close_websocket()
            await self._transport_disconnected(reason, has_error)

    async def _do_disconnect(self) -> None:
        """
        Run the two-phase drain-then-close implementation.

        _draining is already set by disconnect() before this coroutine runs,
        so no new message tasks will be created while we drain.

        Phase 1 — Drain:
          Awaits all pending _message_tasks so in-flight handlers can finish
          sending their responses before the socket closes.

        Phase 2 — Close:
          Server path: closes the socket directly, which unblocks recv() with
            ConnectionClosed. accept()'s finally handles teardown.
          Client path: cancels _receive_task, which unblocks recv() with
            CancelledError. _run_receive_task()'s finally handles teardown.
        """
        if not self._websocket:
            return

        self._debug_message('Gracefully disconnecting WebSocket')

        # Phase 1: let in-flight handlers finish (_draining already set)
        await self._drain_message_tasks()

        # Phase 2: unblock recv() so the receive loop exits
        if self._receive_task and not self._receive_task.done():
            # Client path: cancel the task — _run_receive_task owns cleanup
            self._receive_task.cancel()
            try:
                await self._receive_task
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            self._receive_task = None
        else:
            # Server path: close the socket — accept()'s finally owns cleanup
            await self._close_websocket()

        self._debug_message('WebSocket disconnected successfully')

    def disconnect(self) -> asyncio.Task:
        """
        Initiate a graceful disconnect and return the Task.

        Sets _draining immediately (synchronous) so no new message tasks are
        created from this point, then schedules _do_disconnect() as an asyncio
        Task. Returns the Task so callers choose how to handle it:

            self._transport.disconnect()          # fire-and-forget (on_* handlers)
            await self._transport.disconnect()    # wait for completion (normal callers)

        Both forms are valid — asyncio.Task is awaitable.

        Safe to call multiple times, and this is what makes that true: a second
        call while the first drain is still running returns THAT task rather than
        starting another, so two callers cannot tear the same socket down twice
        and either of them can await the one drain that is happening.
        """
        # Set draining synchronously before any event-loop switch so the
        # receive loop stops creating new tasks immediately.
        self._draining = True
        if self._drain_task is None or self._drain_task.done():
            self._drain_task = asyncio.create_task(self._do_disconnect())
        return self._drain_task

    @staticmethod
    def _send_done(task: 'asyncio.Future') -> None:
        if not task.cancelled():
            task.exception()

    @classmethod
    async def _await_send(cls, coro) -> None:
        """Await one underlying socket send bounded by ``CONST_SOCKET_TIMEOUT``.

        Uses ``asyncio.wait`` rather than ``asyncio.wait_for`` so a caller's
        ``CancelledError`` arriving in the same event-loop turn as send
        completion is never dropped on Python 3.10/3.11 (matching
        ``DAPClient._send_within``).
        """
        task = asyncio.ensure_future(coro)
        task.add_done_callback(cls._send_done)
        try:
            await asyncio.wait({task}, timeout=CONST_SOCKET_TIMEOUT)
        except asyncio.CancelledError:
            task.cancel()
            raise
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
            if task.cancelled():
                raise asyncio.TimeoutError() from None
        task.result()

    async def send(self, message: Dict[str, Any]) -> None:
        """
        Send a DAP message with automatic format selection.

        Handles both standard JSON messages and DAP binary messages with
        data payloads. Automatically chooses appropriate WebSocket message
        format based on message content.

        Args:
            message: DAP message to send

        Raises:
            ConnectionError: If not connected
            ValueError: If message is invalid, or (on a client connection) over the server's
                message limit, ``CONST_WS_MAX_SIZE``
        """
        if not self.is_connected():
            raise ConnectionError('WebSocket not connected. Call connect() or accept() first.')

        ws = self._websocket
        if not ws:
            raise ConnectionError('WebSocket connection lost before send')

        is_fastapi = fastapi and WebSocket is not None and isinstance(ws, WebSocket)
        binary_data = None
        arguments = message.get('arguments', {})
        # A write_stream event carries its data in ``body``, as a DAP event carries its fields.
        # Only that event: another event's body may hold a ``data`` member that is plain JSON
        if message.get('event') == STREAM_EVENT and 'data' in (message.get('body') or {}):
            arguments = message['body']

        try:
            if 'data' in arguments:
                # Binary message - use DAP binary format. The type is looked at before anything is
                # converted: bytes(...) first would raise on a str, turn an int into that many zero
                # bytes, and copy a bytearray or memoryview that can be sent as it is
                binary_data = arguments['data']
                if isinstance(binary_data, str):
                    binary_data = binary_data.encode('utf-8')
                elif not isinstance(binary_data, (bytes, bytearray, memoryview)):
                    binary_data = dumps_json(binary_data).encode('utf-8')

                # Create debug version for logging (a memoryview's len counts items, not bytes)
                size = binary_data.nbytes if isinstance(binary_data, memoryview) else len(binary_data)
                arguments['data'] = f'<{size} bytes>'
                if self._debug_protocol_on():
                    self._debug_protocol(traced('SEND', message))
                arguments.pop('data', None)

                # Create DAP binary message: JSON header + newline + binary data, refused
                # before it is built when it is over what the server takes
                json_header = dumps_json(message).encode('utf-8')
                self._refuse_over_limit(len(json_header) + 1 + size)
                combined_message = json_header + b'\n' + binary_data

                if is_fastapi:
                    await self._await_send(ws.send_bytes(combined_message))
                else:
                    await self._await_send(ws.send(combined_message))

            else:
                # Standard JSON message
                if self._debug_protocol_on():
                    self._debug_protocol(traced('SEND', message))

                if is_fastapi:
                    await self._await_send(ws.send_text(dumps_json(message, separators=(',', ':'), ensure_ascii=False)))
                else:
                    # dumps_json writes ASCII only, so the text's length is its size in bytes
                    text = dumps_json(message)
                    self._refuse_over_limit(len(text))
                    await self._await_send(ws.send(text))

        except asyncio.TimeoutError:
            err_msg = f'Send timeout after {CONST_SOCKET_TIMEOUT} seconds'
            self._connected = False
            self._disconnect_reason = err_msg
            self._disconnect_has_error = True
            self._debug_message(f'WebSocket send timeout after {CONST_SOCKET_TIMEOUT}s')
            self.disconnect()
            raise ConnectionError(err_msg)

        except (ConnectionResetError, BrokenPipeError) as e:
            self._connected = False
            self._debug_message(f'Connection lost during send: {e}')
            raise ConnectionError(f'Connection lost during send: {e}')

        except Exception as e:
            self._debug_message(f'Failed to send message: {e}')
            raise

        finally:
            # Restore binary data field if it was modified
            if binary_data:
                arguments['data'] = binary_data

    async def send_text_raw(self, text: str) -> None:
        """Send an already-serialized JSON DAP text frame without re-running json.dumps()."""
        if not self.is_connected():
            raise ConnectionError('WebSocket not connected. Call connect() or accept() first.')

        if not self._websocket:
            raise ConnectionError('WebSocket connection lost before send')

        try:
            if self._is_fastapi_websocket():
                await self._websocket.send_text(text)
            else:
                self._refuse_over_limit(len(text) if text.isascii() else len(text.encode('utf-8')))
                await self._websocket.send(text)

        except asyncio.TimeoutError:
            self._connected = False
            self._debug_message(f'WebSocket send timeout after {CONST_SOCKET_TIMEOUT}s')
            raise ConnectionError(f'Send timeout after {CONST_SOCKET_TIMEOUT} seconds')

        except (ConnectionResetError, BrokenPipeError) as e:
            self._connected = False
            self._debug_message(f'Connection lost during send: {e}')
            raise ConnectionError(f'Connection lost during send: {e}')

        except Exception as e:
            self._debug_message(f'Failed to send message: {e}')
            raise

    def _refuse_over_limit(self, size: int) -> None:
        """
        Refuse a message the server would not take, before a client connection sends it.

        The server closes the connection on a message over its limit (code 1009), which fails
        every request on it with no word of why; refused here, only this message fails and the
        connection stays up. A server-side socket (``accept``) is not bounded here: what it
        sends is its own answer, and the receiving client sets its own limit.

        Args:
            size: The message's size in bytes, as it would go on the wire.

        Raises:
            ValueError: The message is over ``CONST_WS_MAX_SIZE``; the error names both sizes.
        """
        if self._is_fastapi_websocket() or size <= CONST_WS_MAX_SIZE:
            return
        raise ValueError(
            f'The message is {size} bytes; the server takes at most {CONST_WS_MAX_SIZE} bytes in one '
            'WebSocket message: send it in parts under the limit (several pipe writes, or several fs_write calls)'
        )
