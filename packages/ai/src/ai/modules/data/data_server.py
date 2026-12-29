"""
DataServer: WebSocket Proxy for DAP-Based Mid-Tier Data Operations.

This module implements the middle layer in a three-tier distributed data pipeline.
It serves as a proxy that forwards Debug Adapter Protocol (DAP) traffic over WebSockets
between clients (such as ALB servers) and backend data processing engines.

Primary Responsibilities:
--------------------------
1. Acts as the mid-tier of the pipeline stack, bridging the frontend ALB layer with backend engine nodes.
2. Accepts incoming WebSocket connections on `/data/service`.
3. On receiving a 'launch' command, it initiates a new backend data processor with the appropriate pipeline configuration.
4. On receiving an 'attach' command, it attaches the client to an existing backend data processing session.
5. On 'disconnect', it terminates the session and tears down associated WebSocket connections.
6. For all other DAP commands, it transparently proxies requests and responses.

Designed for integration with a FastAPI application and built on top of the ai.web debug server stack.
"""

import contextlib
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, Optional, Tuple
import hashlib
import hmac
from fastapi import WebSocket
from dataclasses import dataclass, field
import engLib
from hosting import is_hosted
from starlette.websockets import WebSocketState
from rocketlib import IEndpointBase, setNodeChannel
from ai.common.dap import DAPBase, TransportWebSocket
from ai.account.base import OutOfCreditsError, SubscriptionRequiredError
from ai.constants import (
    CONST_CHANNEL_CHUNK,
    CONST_CHANNEL_HANDLER_TIMEOUT,
    CONST_SPEND_ALLOW_SECONDS,
    CONST_SPEND_CHECK_TIMEOUT,
    CONST_SPEND_LATE_GRACE_SECONDS,
)
from .channel import ChannelError, ChannelUnavailable, task_channel
from .caller_context import pending_caller
from .data_conn import DataConn

if TYPE_CHECKING:
    from ai.web import WebServer

#: Seconds a node's door waits for EaaS's answer: past the longest a handler runs there, so EaaS answers first.
CONST_NODE_REQUEST_TIMEOUT = CONST_CHANNEL_HANDLER_TIMEOUT + 5.0

# Close code for a refused connection; before accept the client sees HTTP 403
CONST_DATA_REFUSED = 1008

# Handshake header naming the engine's connection; the task echoes it when the connection ends
CONST_CHANNEL_ID_HEADER = 'x-channel-id'


def token_matches(presented: str, token_sha256: Optional[str]) -> bool:
    """
    Tell whether ``presented`` is the run's channel token.

    Args:
        presented: The credential a client sent.
        token_sha256: Hex SHA-256 of the run's token; ``None`` matches nothing.

    Returns:
        bool: True when ``sha256(presented)`` equals ``token_sha256``.
    """
    if not token_sha256:
        return False
    digest = hashlib.sha256(presented.encode('utf-8')).hexdigest()

    # Bytes, so a malformed non-ASCII expected value is a mismatch rather than a TypeError
    return hmac.compare_digest(digest.encode('ascii'), token_sha256.encode('utf-8'))


@dataclass
class DATA_CONTROL:
    token: str = ''
    apikey: str = ''


class DataServer(DAPBase):
    """
    DataServer manages incoming data processing connections over WebSocket/DAP.

    This server serves as the central hub for managing sessions in the
    distributed data processing pipeline. It maintains processor registries, handles client
    connections, and provides data operation lifecycle management including automatic cleanup
    of expired sessions.

    Responsibilities:
    - Accepting new WebSocket connections at `/data/service`
    - Creating DataConnection instances for each new client
    - Managing data processor registration and lifecycle
    - Broadcasting events to data operation monitors
    - Automatic cleanup of completed operations
    - Providing operation status and metrics

    Architecture:
        Client (Data Tools) → ALB → DataServer → Backend Data Engine
    """

    def __init__(
        self,
        server: 'WebServer',
        token_sha256: Optional[str] = None,
        on_closed: Optional[Callable[[Optional[str]], None]] = None,
        **kwargs,
    ) -> None:
        """Initialize the DataServer with a back-reference for lazy target lookup.

        For sourceless pipelines (agentic, etc.) ``state.target`` is never
        set; ``_target`` returns ``None`` and data-bearing operations on
        ``DataConn`` raise a controlled error via ``_require_target()``.

        Args:
            server: The parent WebServer; used for lazy ``state.target`` reads.
            token_sha256: Hex SHA-256 of the run's channel token, which a
                connection must present; ``None`` refuses every connection.
            on_closed: Called with the engine's connection id when an accepted
                connection ends while the server still listens.
            **kwargs: Additional arguments passed to the parent ``DAPBase``.
        """
        # Hold the server reference for lazy target lookup.
        self._server = server

        # A hosted task asks EaaS for credit before every getPipe(); any other
        # sets no gate. Either way the engine's one call is made here, at its
        # start, so node code can never set the gate after
        engLib.setPipeGate(require_credit if is_hosted() else None)

        # A node's doors (self.state, self.files, self.database, self.vector and self.graph) ask EaaS over
        # this channel, which decides whose state, files and databases those are
        setNodeChannel(node_request, CONST_CHANNEL_CHUNK)

        # Only the token's hash is known here; None fails closed
        self._token_sha256 = token_sha256

        # Tells the engine to reconnect; see listen()
        self._on_closed = on_closed

        # Socket currently holding the channel (one live connection at a time)
        self._live: Optional[WebSocket] = None

        # Initialize parent with server identification
        super().__init__(module='DATA-SERVER', **kwargs)

    @property
    def _target(self) -> Optional[IEndpointBase]:
        """Read the current target endpoint lazily from ``server.app.state``.

        Returns ``None`` if no source node has registered a target yet
        (e.g., for sourceless / agentic pipelines).
        """
        return getattr(self._server.app.state, 'target', None)

    async def _dapbase_on_connected(self, conn: DataConn) -> None:
        """
        Handle a new WebSocket connection by adding it to the active connections.

        This method is called when a new client connects to the server. It
        registers the connection and prepares it for receiving messages.

        Args:
            conn (DataConnection): The newly established WebSocket connection
        """
        # Log the new connection for debugging purposes
        self.debug_message('Data connection established')

    async def _dapbase_on_disconnected(self, conn: DataConn) -> None:
        """
        Handle a WebSocket disconnection by cleaning up the connection registry.

        This method is called when a client disconnects from the server. We need
        to remove the connection from processors and monitors, and if the operation
        was launched, not executed, auto stop it.

        Args:
            conn (DataConnection): The disconnected WebSocket connection
        """
        # Log the disconnection for debugging purposes
        self.debug_message('Data connection disconnected.')

    def _authorized(self, websocket: WebSocket) -> bool:
        """
        Check the handshake's ``Authorization`` header against the run's token hash.

        Args:
            websocket (WebSocket): The connection, not yet accepted.

        Returns:
            bool: True when the SHA-256 of the presented token is this run's;
            False otherwise, and always False when the server has no hash.
        """
        presented = websocket.headers.get('authorization', '').removeprefix('Bearer ').strip()
        return token_matches(presented, self._token_sha256)

    def _listening(self) -> bool:
        """
        Tell whether this task's web server is still accepting connections.

        Returns:
            bool: True while uvicorn has bound its socket and no stop is pending.
        """
        uvicorn = getattr(self._server, 'server', None)
        return bool(getattr(uvicorn, 'started', False)) and not getattr(uvicorn, 'should_exit', False)

    def _channel_busy(self) -> bool:
        """
        Tell whether another connection holds the channel.

        The holder counts until either side has closed it, not until its
        handlers drain, so a reconnect is never blocked by a slow handler.

        Returns:
            bool: True while the holder is handshaking or open.
        """
        live = self._live
        if live is None:
            return False
        return WebSocketState.DISCONNECTED not in (live.client_state, live.application_state)

    async def listen(self, websocket: WebSocket) -> None:
        """
        Authenticate an incoming WebSocket connection, accept it and service it.

        The run's token is checked on the handshake, before accept: a
        connection without it, or arriving while another one is live, is
        closed unaccepted (HTTP 403) and never reaches a ``DataConn``.

        Listen is not a traditional receive loop. Since we are using
        FastAPI and websockets, listen has already established the connection
        so we just need to let the framework know we are connected. For
        a TCP/IP connection, this would be the equivalent of accepting
        the connection on a socket, and waiting for messages to be received.

        Args:
            websocket (WebSocket): The FastAPI WebSocket object.
        """
        if not self._authorized(websocket):
            self.debug_message('Data connection refused: missing or wrong token')
            await websocket.close(code=CONST_DATA_REFUSED)
            return

        if self._channel_busy():
            self.debug_message('Data connection refused: the channel is in use')
            await websocket.close(code=CONST_DATA_REFUSED)
            return

        # Claim the channel before the first await, so a concurrent handshake sees it
        self._live = websocket

        # The engine names each connection; the close signal echoes the name
        channel_id = websocket.headers.get(CONST_CHANNEL_ID_HEADER)

        try:
            # Allocate a new connection
            transport = TransportWebSocket()
            conn = DataConn(server=self, transport=transport)
            conn.channel_id = channel_id

            # Signal we are connected
            await self._dapbase_on_connected(conn)

            # Accept the connection and start servicing it. This will not
            # return until the connection is closed
            await transport.accept(websocket=websocket)

            # Signal we are disconnected
            await self._dapbase_on_disconnected(conn)

        finally:
            # A newer connection may already hold the channel
            if self._live is websocket:
                self._live = None

    async def _closing(self, conn: DataConn, channel_id: Optional[str]) -> None:
        """
        React to the socket closing, before its handlers are drained.

        The task's own pending requests fail now, and the engine is told to
        reconnect — but only while this server still listens, or the signal
        would call it to a port the task no longer holds.

        Args:
            conn (DataConn): The connection whose socket closed.
            channel_id (Optional[str]): The engine's name for it, from the handshake.
        """
        conn.fail_pending(ConnectionError('the engine disconnected'))
        task_channel.detach(conn)
        if self._on_closed is not None and self._listening():
            self._on_closed(channel_id)


# Until when the last "allowed" answer stands for a binding WITHOUT a caller (a
# scan source's own getPipe), so a job asks once per window, not per object
_allowed_until = 0.0

# The same, per PAYING UNIT for the bindings the data path opens (plan P9):
# (orgId, address, controlId). EaaS checks the limit of the org the binding's
# control pays from, which the caller's orgId alone does not name, so
# the control is part of the key; the address keeps a paid pipe of identical
# content on the same engine apart (the subscription gate). An allow for one
# control never answers for another
_allowed_units: Dict[tuple, float] = {}

# One question at a time PER PAYING UNIT: the threads that open the same unit's pipes together wait for its
# one answer. Two units never wait for each other: a shared engine serves many controls, and one lock for all
# of them put every pipe the engine opened behind whichever question was out (measured 2026-12-28: 23 controls
# on one engine, each asked about every five seconds, one after another). ``_tables`` guards the dictionaries
# only and is never held across a question. A unit's lock is kept only while a thread holds it or waits for it
# (``_Asking.borrowers``): the key names a control, so a lock kept longer would stay for every control the
# engine ever served.
_tables = threading.Lock()


@dataclass
class _Asking:
    """The lock one paying unit's questions are asked under, and how many threads hold it or wait for it."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    borrowers: int = 0


_asking: Dict[Optional[tuple], _Asking] = {}

# How many times EaaS has told this task to forget its allows (``forget_allows``). A question that was out
# when one arrived was answered from before it: its allow is not kept, and a late answer to it opens nothing
_stops = 0


@contextlib.contextmanager
def _one_question_at_a_time(unit: Optional[tuple]) -> Iterator[None]:
    """
    Hold the lock one paying unit's questions are asked under, for the body.

    The lock is made for the first thread that needs it and dropped when the
    last one that holds it or waits for it is done. A thread counts from
    before it starts to wait, so a lock another thread is about to take is
    never dropped, and two threads of one unit never get two locks.

    Args:
        unit: The paying unit, or None for a binding without a caller.
    """
    with _tables:
        asking = _asking.get(unit)
        if asking is None:
            asking = _asking[unit] = _Asking()
        asking.borrowers += 1
    try:
        with asking.lock:
            yield
    finally:
        with _tables:
            asking.borrowers -= 1
            if not asking.borrowers:
                del _asking[unit]


def forget_allows() -> None:
    """
    Forget every allow this task holds: the next pipe each paying unit opens asks EaaS again.

    EaaS sends for this (``CONST_SPEND_STOP_COMMAND``) when an org that pays
    for work on this engine runs out of credit. It does not say which unit:
    the unit that ran out is refused when it asks, and the others are
    allowed again. With no allow left, a late answer opens no pipe either
    (``require_credit``'s grace needs a recent allow).
    """
    global _allowed_until, _stops
    with _tables:
        _allowed_units.clear()
        _allowed_until = 0.0
        _stops += 1


def require_credit() -> None:
    """
    Engine pipe gate: refuse the binding being opened when its paying unit may not open a pipe.

    Raises:
        OutOfCreditsError: The paying unit is out of credit.
        SubscriptionRequiredError: The caller has no subscription to the
            subscription-priced publication the binding serves (plan 8.4).
        RuntimeError: Nobody answered the check, and the unit holds no recent allow.
    """
    global _allowed_until
    caller = pending_caller()
    unit = (
        (str(caller.get('orgId') or ''), str(caller.get('address') or ''), str(caller.get('controlId') or ''))
        if caller
        else None
    )
    with _one_question_at_a_time(unit):
        # Step 1: a recent allow for the same paying unit answers without asking
        now = time.monotonic()
        with _tables:
            allowed_until = _allowed_units.get(unit, 0.0) if unit is not None else _allowed_until
            stops = _stops
        if now < allowed_until:
            return
        # Step 2: ask EaaS, naming the caller so the answer is about THEIR
        # paying unit (plan 8.3), not the engine starter's; the binding's
        # request id lets EaaS find the control it recorded for the binding
        named = ('userId', 'orgId', 'address', 'rung', 'correlationId')
        arguments = {'caller': {k: caller.get(k) for k in named}} if caller else None
        try:
            reply = task_channel.request_sync('spend.check', arguments, timeout=CONST_SPEND_CHECK_TIMEOUT)
        except (ChannelUnavailable, ChannelError) as e:
            # A LATE answer is not a refusal: the unit was allowed a moment ago, and a busy server
            # says nothing about its credit. The pipe opens on that allow, which is not renewed, so
            # the next pipe asks again and the unit runs at most CONST_SPEND_LATE_GRACE_SECONDS
            # past the window of the last allow the server really gave. A unit never allowed
            # (allowed_until is 0) has nothing to open on, and neither has one whose allow EaaS
            # told the task to forget while the question was out
            late = isinstance(e, ChannelError) and e.message == 'timeout'
            with _tables:
                stopped = stops != _stops
            if (
                late
                and not stopped
                and allowed_until
                and time.monotonic() < allowed_until + CONST_SPEND_LATE_GRACE_SECONDS
            ):
                return
            # No answer and no recent allow: no pipe
            raise RuntimeError(f'No credit check answered: {getattr(e, "message", e)}') from None
        if reply.body.get('refusal'):
            # A refusal ends the allow the unit held: a late answer after it must open nothing
            with _tables:
                if unit is not None:
                    _allowed_units.pop(unit, None)
                else:
                    _allowed_until = 0.0
            # The answer names which refusal it is; credit is the unnamed one
            if reply.body.get('code') == SubscriptionRequiredError.code:
                raise SubscriptionRequiredError(reply.body['refusal'], address=unit[1] if unit else '')
            raise OutOfCreditsError(reply.body['refusal'])
        # Step 3: remember the allow for this unit only, for as long as the server said it stands
        # (an answer that names no time stands for the shortest), and forget every allow that can
        # no longer answer for a late one: the key names a control, so without this the table would
        # keep one entry per control the engine ever served
        valid_for = float(reply.body.get('validFor') or CONST_SPEND_ALLOW_SECONDS)
        now = time.monotonic()
        with _tables:
            if stops != _stops:
                # EaaS told the task to forget its allows while this question was out: the answer
                # is from before that. This pipe opens on it; nothing is kept, so the next one asks
                return
            if unit is not None:
                spent = now - CONST_SPEND_LATE_GRACE_SECONDS
                for expired in [key for key, until in _allowed_units.items() if until <= spent]:
                    del _allowed_units[expired]
                _allowed_units[unit] = now + valid_for
            else:
                _allowed_until = now + valid_for


def node_request(command: str, arguments: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Any]:
    """
    One request of a node's door, over the task channel: ``self.state``, ``self.files``, ``self.database``,
    ``self.vector`` and ``self.graph`` alike.

    The node's door already put the binding and its own key, path or statement in ``arguments``; EaaS
    decides whose state, files and databases they are. The wait is a little past the longest EaaS lets a
    handler run, so EaaS's own answer (a statement's ``timeout``, with its kind) arrives before this gives up.

    Args:
        command: The channel command (``state.get``, ``fs_open``, ``db.read``, ``vec.search`` ...).
        arguments: The request arguments.
        data: A binary payload of at most one channel chunk.

    Returns:
        ``(body, data)`` as EaaS answered.

    Raises:
        ChannelUnavailable: No channel, or it closed during the request.
        ChannelError: EaaS refused, with its reason.
    """
    reply = task_channel.request_sync(command, arguments, data=data, timeout=CONST_NODE_REQUEST_TIMEOUT)
    return reply.body, reply.data
