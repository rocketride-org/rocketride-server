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

import json
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional, Sequence, Tuple
import hashlib
import hmac
from fastapi import WebSocket
from dataclasses import dataclass
import engLib
from hosting import is_hosted
from starlette.websockets import WebSocketState
from rocketlib import IEndpointBase, debug, setNodeChannel, setNodeGateway, warning
from ai.common.dap import DAPBase, TransportWebSocket
from ai.account.base import OutOfCreditsError, SubscriptionRequiredError
from ai.constants import CONST_CHANNEL_CHUNK, CONST_SPEND_ALLOW_SECONDS, CONST_SPEND_CHECK_TIMEOUT
from .channel import ChannelError, ChannelUnavailable, task_channel
from .caller_context import pending_caller
from .data_conn import DataConn, trace_binding

if TYPE_CHECKING:
    from ai.egress.client import NodeGateway
    from ai.web import WebServer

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
        # start, so node code can never set the gate after (R389)
        engLib.setPipeGate(require_credit if is_hosted() else None)

        # A node's self.state and self.files ask EaaS over this channel, which
        # decides whose state and files those are (plan 5.7)
        setNodeChannel(node_request, CONST_CHANNEL_CHUNK)

        # A node's self.server builds its clients from the egress section of
        # the task file (egress proxy plan §2); without one every call raises
        setNodeGateway(_node_gateway())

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
# control pays from (R525), which the caller's orgId alone does not name, so
# the control is part of the key; the address keeps a paid pipe of identical
# content on the same engine apart (the subscription gate). An allow for one
# control never answers for another
_allowed_units: Dict[tuple, float] = {}

# One question at a time: the threads that open pipes together wait for its answer
_asking = threading.Lock()


def require_credit() -> None:
    """
    Engine pipe gate: refuse the binding being opened when its paying unit may not open a pipe.

    Raises:
        OutOfCreditsError: The paying unit is out of credit.
        SubscriptionRequiredError: The caller has no subscription to the
            subscription-priced publication the binding serves (plan 8.4).
        RuntimeError: Nobody answered the check.
    """
    global _allowed_until
    caller = pending_caller()
    unit = (
        (str(caller.get('orgId') or ''), str(caller.get('address') or ''), str(caller.get('controlId') or ''))
        if caller
        else None
    )
    with _asking:
        # Step 1: a recent allow for the same paying unit answers without asking
        now = time.monotonic()
        allowed_until = _allowed_units.get(unit, 0.0) if unit is not None else _allowed_until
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
            # No answer, no pipe
            raise RuntimeError(f'No credit check answered: {getattr(e, "message", e)}') from None
        if reply.body.get('refusal'):
            # The answer names which refusal it is; credit is the unnamed one
            if reply.body.get('code') == SubscriptionRequiredError.code:
                raise SubscriptionRequiredError(reply.body['refusal'], address=unit[1] if unit else '')
            raise OutOfCreditsError(reply.body['refusal'])
        # Step 3: remember the allow for this unit only, and forget every allow whose window has
        # passed: the key names a control, so without this the table would keep one entry per control
        # the engine ever served
        if unit is not None:
            now = time.monotonic()
            for expired in [key for key, until in _allowed_units.items() if until <= now]:
                del _allowed_units[expired]
            _allowed_units[unit] = now + CONST_SPEND_ALLOW_SECONDS
        else:
            _allowed_until = time.monotonic() + CONST_SPEND_ALLOW_SECONDS


def node_request(command: str, arguments: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Any]:
    """
    One ``self.state`` / ``self.files`` request from a node, over the task channel (plan 5.7).

    The node's door already put the binding (``traceId``) and its own key or
    path in ``arguments``; EaaS decides whose state and files they are.

    Args:
        command: The channel command (``state.get``, ``fs_open``, ...).
        arguments: The request arguments.
        data: A binary payload of at most one channel chunk.

    Returns:
        ``(body, data)`` as EaaS answered.

    Raises:
        ChannelUnavailable: No channel, or it closed during the request.
        ChannelError: EaaS refused, with its reason.
    """
    reply = task_channel.request_sync(command, arguments, data=data)
    return reply.body, reply.data


def task_file_path(argv: Sequence[str]) -> Optional[str]:
    """
    The task file this engine runs, found on the command line as the engine finds it.

    The engine strips its own options before the script sees ``sys.argv`` and
    runs every later argument that is not an option as a task file
    (``executeArguments``). The server's comes first (``task_argv`` puts it
    right after the script), ahead of anything a pipeline adds, so the first
    one is taken.

    Args:
        argv: The command line, the script first.

    Returns:
        The path, or None when there is none.
    """
    for arg in argv[1:]:
        if not arg.startswith('-'):
            return arg
    return None


def _node_gateway(argv: Optional[Sequence[str]] = None) -> Optional['NodeGateway']:
    """
    This engine's egress proxy, from the ``egress`` section of its launch line, else of its task file (egress proxy plan §2).

    The server's launch puts the section, this launch's token included, on
    the launch line the engine read from its stdin at start-up (R294), and
    the engine hands it over in memory (``engLib.launchEgress()``): the task
    file holds the addresses only. The file is read only for a task without
    a launch line (an engine started by hand with a task file of its own).
    It is read here because nothing else has it yet: ``rocketlib.getTask()``
    answers only on the engine's main task thread inside the task's window,
    which opens when ``processArguments`` runs, after this server started.
    Only the section is kept; the rest of the file is dropped at return.

    The engine's alone (R389): the gateway it builds carries the engine's
    token and aims at the real proxy, so it is built once, for the engine's
    one ``setNodeGateway`` call, never handed to node code.

    Args:
        argv: The command line; ``sys.argv`` when None.

    Returns:
        The gateway, or None when there is no launch line's section and no
        readable task file, the file names no proxy (the proxy is off, or this
        runtime is not wired to it yet), the file says a launch line is due
        (its section is the line's alone), or the section is not usable
        (warned). Without one, ``self.server`` raises ``GatewayError``: a
        node fails closed, never around the proxy.
    """
    # Step 1: the launch line's section, held by the engine in memory
    section = engLib.launchEgress()
    if section is not None:
        task: Any = {'egress': section}
    else:
        # Step 2: no line: the task file, if this process was started with one
        path = task_file_path(sys.argv if argv is None else argv)
        if path is None:
            return None
        try:
            with open(path, 'r', encoding='utf-8') as f:
                task = json.load(f)
        except (OSError, ValueError) as e:
            debug(f'egress: no task file to read the proxy from ({type(e).__name__})')
            return None
        if not isinstance(task, dict) or task.get('egress') is None:
            return None

        # A task whose secrets ride a launch line has no token in its file:
        # the engine holds no line for it, and refuses the task when it loads
        if task.get('launchLine') is not None:
            debug('egress: the task file expects a launch line this engine does not hold; no proxy')
            return None

    # Step 3: the gateway; imported only now, so an engine with no proxy never
    # loads the egress client and its dependencies
    from ai.egress.client import EgressConfigError, NodeGateway, set_binding_source

    try:
        gateway = NodeGateway.from_task(task)
    except EgressConfigError as e:
        # The messages name a field or a listener, never the token
        warning(f'egress: the engine names a proxy it cannot use: {e}')
        return None

    # Step 3: every request to the proxy names the binding of the request
    # current where it is made (R396), from the request trees this
    # connection opens; engine work names the explicit none
    set_binding_source(trace_binding)

    # Step 4: a node's own boto3/botocore client names it too (R401): every
    # botocore session built from now on adds it to its requests to the
    # proxy, and to nothing else; without botocore nothing is installed
    from ai.egress.aws_sdk import install_botocore_binding_hook

    install_botocore_binding_hook(gateway.proxy_origins())
    return gateway
