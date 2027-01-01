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
TaskConn: Unified DAP Connection Handler for Task Management System.

This module implements a comprehensive DAP (Debug Adapter Protocol) connection handler
that combines multiple command processing capabilities into a single unified interface.
It serves as the primary connection point for DAP clients to interact with computational
tasks, providing task lifecycle management, data processing, and event monitoring
through a single WebSocket connection.

Primary Responsibilities:
--------------------------
1. Provides a unified DAP interface combining task, data, and monitor commands
2. Manages WebSocket connections for DAP clients with complete protocol support
3. Routes DAP commands to appropriate specialized command handlers
4. Handles task lifecycle operations (execute, the only start; attach, terminate)
5. Facilitates real-time data processing requests to running tasks
6. Manages event monitoring and subscription services
7. Provides connection management and transport layer integration
8. Delegates complex operations to backend task instances

Command Categories:
-------------------
- Task Commands: lifecycle management (execute, the only start; attach, terminate, pause, continue)
- Data Commands: real-time data processing requests (ext_process)
- Monitor Commands: event subscription and monitoring (ext_monitor)
- Standard DAP: debugging protocol commands (initialize, breakpoints, etc.)

Architecture:
-------------
Uses multiple inheritance to combine specialized command handlers:
- TaskCommands: Task lifecycle and debugging session management
- DataCommands: Data processing request handling
- MonitorCommands: Event monitoring and subscription management
- DAPConn: Base DAP protocol implementation

This design provides a single connection point while maintaining separation
of concerns through specialized command handler classes.
"""

import asyncio
import inspect
import json
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union
from rocketride import EVENT_TYPE
from rocketride.core.constants import STREAM_EVENT
from ai.common.dap import DAPConn, TransportBase
from ai.constants import (
    CONST_ACCEPT_PROTOCOL_1,
    CONST_AUTH_MAX_ATTEMPTS_PER_CONN,
    CONST_SERVER_FEATURES,
    CONST_WIRE_PROTOCOL,
)
from . import legacy_wire, refusal_log, run_log_seal
from .types import SessionChanged, TaskError, handler_refusals, holding_standing, note_refusal, session_standing
from .commands.cmd_task import TaskCommands
from .commands.cmd_data import DataCommands
from .commands.cmd_submit import SubmitCommands
from .commands.cmd_monitor import MonitorCommands
from .commands.cmd_misc import MiscCommands
from .commands.cmd_cprofile import CProfileCommands
from .commands.cmd_account import AccountCommands
from .commands.cmd_app import AppCommands
from .commands.cmd_credentials import CredentialsCommands
from .commands.cmd_consent import ConsentCommands
from .commands.cmd_public import PublicCommands
from .commands.cmd_deploy import DeployCommands
from .commands.cmd_pipe import DeployPipeCommands
from .commands.cmd_log import LogCommands
from .commands.cmd_store import StoreCommands
from ai.account.models import (
    AccountInfo,
    RequestContext,
    resolve_task_permissions,
    resolve_team_permissions,
)
from ai.common.account import AccountPipelineValidation

# Only import for type checking to avoid circular import errors
if TYPE_CHECKING:
    from .task_control import TaskControl
    from .task_engine import TaskEngine
    from .task_server import TaskServer

"""
Permissions Management

task.monitor        Allow turning on/off monitoring for a specific task
task.data           Allow submitting data to a specific task
task.control        Allow execute/terminate
task.debug          Kept for a new use; nothing checks it since the launch command went
app.publish         Allow publishing an app (ai.account.models.PUBLISH_PERMISSIONS)
pipeline.publish    Allow publishing a pipeline
node.publish        Allow publishing a node
"""


#: The longest one expiry timer waits: a key that lasts months is looked at again this often
CONST_EXPIRY_RECHECK_SECONDS = 3600.0


# ---------------------------------------------------------------------------
# Command gate for endpoints-scoped API keys
# ---------------------------------------------------------------------------
#
# A key with an ``endpoints`` scope (a machine webhook's key, the MCP widget's
# caller-minted upload key) is the OWNER's ``rr_`` key: its session carries
# the owner's ``userId`` and org. The scope binds it to addresses, and only
# the commands that resolve runs apply that binding. Handlers that act on the
# account itself (account and key issuance, deploy, app pins, history, the
# user's file and pipeline stores, the profiler, starting a new run) check
# only the identity and never look at the scope, so a key that is public by
# nature (configured into a third party, handed to a sandboxed widget) would
# reach them. The socket's command set is therefore fixed here, at dispatch,
# as an explicit allow-list. Everything else -- including commands added
# later -- is refused (fail closed). Unscoped credentials are not affected.
#
# Allowed: the SDK handshake (``auth``/``deauth``), liveness and identity, and
# every command whose targets are runs and which applies the scope to each of
# them -- through the shared resolver (``get_control``: the data pipe, the
# per-pipe monitor subscription, status, pipeline, terminate, restart) or the
# listing filters (``rrext_get_tasks``, ``rrext_list_tasks``, the run-log
# streams). Each of those still applies its own run-scoped permission check.
# Not allowed although run-shaped: ``rrext_get_token`` (resolves by project
# and source without the scope), ``rrext_dashboard`` and
# ``rrext_list_connections`` (they list the owner's connections, which the
# scope does not filter). ``rrext_monitor`` is allowed, but a ``'*'``
# subscription on a scoped socket delivers only task events inside the scope:
# ``MonitorCommands.send_server_event`` drops every server event (dashboard,
# deploy, billing) for it, for the same reason the dashboard commands are out.
SCOPED_KEY_COMMANDS = frozenset(
    {
        'auth',
        'deauth',
        'rrext_ping',
        'rrext_identify',
        'rrext_process',
        'rrext_submit',
        'rrext_monitor',
        'rrext_get_task_status',
        'rrext_get_pipeline',
        'terminate',
        'restart',
        'rrext_get_tasks',
        'rrext_list_tasks',
        'rrext_log',
    }
)


# ---------------------------------------------------------------------------
# A reply after another principal took the connection (R324)
# ---------------------------------------------------------------------------
#
# A second ``auth`` on a connection replaces the session (``_account_info``)
# while handlers dispatched under the previous one may be suspended at an
# await; a ``deauth`` ends it the same way. The handlers R314 and R324 guard
# refuse for themselves, each saying what stands. The dispatch covers every
# reply, under the same rule (``session_standing``): when an auth or a deauth
# left ANOTHER principal holding the connection by the time a handler answers
# (another person, another org, fewer rights, or no one), the answer, or the
# failure whose text may name the previous session's objects, goes to no one.
# A refresh of the same person's token with the same rights is not another
# principal: whatever spans it is answered as before.

#: The commands that change the session themselves: each answers the session it installs or ends
SESSION_COMMANDS = frozenset({'auth', 'deauth'})

#: The commands whose handler decides for itself what a session that changed under it is answered,
#: by a ruling of its own: ``rrext_validate`` answers the .pipe's own checks and never the keyring's
#: findings (R324, Status's ruling B), so the dispatch does not put its refusal in that answer's place
OWN_ANSWER_COMMANDS = frozenset({'rrext_validate'})

#: The refusal that replaces a reply once another principal holds the connection (R324). The request may
#: have changed something before its answer was withheld, so the caller reads before it resends
REPLY_SESSION_CHANGED = (
    'The session changed while the request ran, so its answer was withheld: '
    'read the current state before sending it again'
)


def scoped_key_commands(account_info: Any) -> Optional[frozenset]:
    """Return the allowed command set for an endpoints-scoped key, else None.

    ``None`` means the session is unscoped and is not gated here. The scope is
    read from the session (``AccountInfo.endpoints``, loaded at hydration),
    the same field the resolver and the listing filters enforce.
    """
    if getattr(account_info, 'endpoints', None) is None:
        return None
    return SCOPED_KEY_COMMANDS


class TaskConn(
    TaskCommands,
    DataCommands,
    SubmitCommands,
    MonitorCommands,
    MiscCommands,
    CProfileCommands,
    AccountCommands,
    AppCommands,
    CredentialsCommands,
    ConsentCommands,
    PublicCommands,
    DeployCommands,
    DeployPipeCommands,
    LogCommands,
    StoreCommands,
    DAPConn,
):
    """
    Unified DAP connection handler combining task management, data processing, and monitoring.

    This class serves as the primary interface for DAP clients to interact with the
    task management system. It combines multiple specialized command handlers through
    multiple inheritance, providing a comprehensive API for task operations while
    maintaining clean separation of concerns.

    Key Features:
    - Complete DAP protocol compliance with extended task management commands
    - Unified connection management for all task-related operations
    - Transport layer abstraction with callback-based event handling
    - Automatic command routing to appropriate specialized handlers
    - Connection lifecycle management with proper cleanup
    - Error handling and diagnostic logging across all command types

    Command Routing:
    - DAP standard commands (initialize, terminate, etc.) → specialized handlers
    - Task commands (execute, the only start; attach) → TaskCommands mixin
    - Data commands (ext_process) → DataCommands mixin
    - rrext_submit (resolve + one request) → SubmitCommands mixin
    - Monitor commands (ext_monitor) → MonitorCommands mixin
    - Generic task commands → delegated to task instances

    Inheritance Hierarchy:
    - TaskCommands: Task lifecycle operations
    - DataCommands: Real-time data processing interface
    - MonitorCommands: Event subscription and monitoring
    - MiscCommands: Miscellaneous utility commands (services, etc.)
    - CProfileCommands: cProfile process profiling (start, stop, status, report)
    - AccountCommands: Account management (profile, keys, organizations, teams, billing)
    - AppCommands: App marketplace (developer, submission, catalog, admin, pricing)
    - CredentialsCommands: rrext_credentials, the caller's keyring (picking and managing credentials)
    - ConsentCommands: rrext_consent, a connection owner's answers to a run's questions (answer, request, list)
    - DAPConn: Base DAP protocol implementation and transport handling

    Attributes:
        _connection_id: Unique identifier for this DAP connection session
        _server: Reference to TaskServer for task lookup and management
        transport: Communication layer for DAP message exchange
        deploy_dispatch: True only on the connection the server's own
            in-process deploy dispatch builds (``start_server_task_as_team``),
            the one start that holds no credential. Set in Python by that
            builder, never from the wire, so no client can claim it; the doors
            read it per binding (``binding_is_dispatch``, R7 C21).
    """

    # No connection a client opens is the deploy dispatch
    deploy_dispatch: bool = False

    #: A refused call is written to the server's log (``refusal_log.write``); not on the server's own in-process
    #: connection: its refusal is raised to who asked for the start, and a call that starts work has its line there
    logs_refusals: bool = True

    # Wakes when the session's credential expires, and the sign-out it started (_watch_expiry)
    _expiry_timer: Optional[asyncio.TimerHandle] = None
    _expiry_sign_out: Optional['asyncio.Future[bool]'] = None
    # The socket has stopped: a handler still finishing arms no timer on it (on_closing)
    _closed_for_good: bool = False

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """
        Initialize a new unified DAP connection with all command handling capabilities.

        Sets up the connection by initializing all specialized command handlers
        and configuring the transport layer for DAP communication. This creates
        a complete DAP endpoint capable of handling task management, data processing,
        and event monitoring through a single WebSocket connection. Account info
        is set when the client sends a successful auth command as the first message.

        Args:
            connection_id (int): Unique identifier for this connection session,
                               used for logging and connection tracking
            server (TaskServer): The server instance managing task lifecycle,
                               registration, and inter-task communication
            transport (TransportBase): Communication transport layer handling
                                     WebSocket messages and DAP protocol encoding
            **kwargs: Additional arguments passed to parent constructors

        Initialization Process:
        1. Initialize base DAPConn with connection naming and transport
        2. Initialize all specialized command handler mixins
        3. Configure transport layer callbacks for message handling
        4. Establish server reference for task operations
        5. Log connection establishment for debugging
        """
        # Create a unique name for this connection for logging and identification
        name = f'CONN-{connection_id}'

        # Initialize all specialized command handler mixins
        # Note: Explicit initialization needed due to multiple inheritance
        DAPConn.__init__(self, module=name, transport=transport)
        MonitorCommands.__init__(self, connection_id, server, transport, **kwargs)
        DataCommands.__init__(self, connection_id, server, transport, **kwargs)
        TaskCommands.__init__(self, connection_id, server, transport, **kwargs)
        MiscCommands.__init__(self, connection_id, server, transport, **kwargs)
        CProfileCommands.__init__(self, connection_id, server, transport, **kwargs)
        AccountCommands.__init__(self, connection_id, server, transport, **kwargs)
        AppCommands.__init__(self, connection_id, server, transport, **kwargs)
        CredentialsCommands.__init__(self, connection_id, server, transport, **kwargs)
        ConsentCommands.__init__(self, connection_id, server, transport, **kwargs)
        DeployCommands.__init__(self, connection_id, server, transport, **kwargs)
        DeployPipeCommands.__init__(self, connection_id, server, transport, **kwargs)
        LogCommands.__init__(self, connection_id, server, transport, **kwargs)
        StoreCommands.__init__(self, connection_id, server, transport, **kwargs)

        # Store connection identifier for tracking and logging
        self._connection_id = connection_id

        # Log connection initialization for debugging and monitoring
        self.debug_message(f'Initializing connection {connection_id}...')

        # Store reference to task server for task lookup and management operations
        self._server = server

        # Account info set when client sends successful auth { auth: apikey } command.
        self._account_info: Optional[AccountInfo] = None
        self._authenticated = False

        # Session generation: bumped by _end_session so a handler that was
        # awaiting when its session ended (a store open) can tell, once it
        # resumes, that what it acquired belongs to an ended session.
        self._session_epoch: int = 0

        # Serialises session transitions (on_auth, on_deauth, _end_session).
        # The transport dispatches requests concurrently, so without it an
        # auth could install a new identity while the previous session's
        # cleanup is still closing handles and detaching debuggers.
        self._session_lock = asyncio.Lock()
        # True while a replacing auth ends the previous session: the dispatch
        # gate answers "session changing" instead of serving or disconnecting
        self._session_transition: bool = False
        # While a replacing auth ends the previous session: the successor's
        # session_standing, set before the end's first await. The old identity
        # stays installed until the end is done, so a reply is judged by who
        # holds the connection once it is (types.holding_standing, R324)
        self._replaced_by: Optional[Tuple[Any, ...]] = None

        # Client IP — set by task_server.listen() immediately after construction,
        # used for per-IP unauthenticated connection tracking.
        self._client_ip: str = ''

        # Connection tracking for server dashboard
        self._connected_at: float = time.time()
        self._messages_in: int = 0
        self._messages_out: int = 0
        self._last_activity: float = time.time()
        self._client_info: Dict[str, str] = {}

        # The wire protocol this connection speaks, negotiated at login
        # (on_auth). Until a login says otherwise it is the server's own, so
        # the commands served before authentication are never translated.
        self._protocol: int = CONST_WIRE_PROTOCOL
        # Protocol-1 open pipes opened by address: (address, pipeId) -> [controlId, ...],
        # because 1.x SDKs keep sending the address instead of the returned controlId.
        self._legacy_pipe_controls: Dict[Tuple[str, int], List[str]] = {}

        # Brute-force guard: per-connection lifetime count of auth requests.
        # Enforced in on_auth against CONST_AUTH_MAX_ATTEMPTS_PER_CONN so a
        # single WebSocket cannot submit an unbounded stream of credentials.
        self._auth_attempts: int = 0

    def build_exception(self, request: Dict[str, Any], e: Exception) -> Dict[str, Any]:
        """
        Build the DAP error packet for a failed request, with a task error's structured fields beside its code.

        The base packet carries ``message`` and, for an exception that has
        one, ``code``. A ``TaskError`` adds the fields its code declares for
        the wire (``TaskError.wire_fields``), so a client reads them without
        reading the prose: ``TASK_AUTH_REQUIRED`` carries ``missing``, a
        ``reason`` when it has no entry, and, on a host with a public origin,
        ``authUrl``.

        Args:
            request: The request that failed.
            e: What it raised.

        Returns:
            The error packet.
        """
        # Step 1: the packet every failure gets: message, code, trace
        response = super().build_exception(request, e)

        # Step 2: a task error's structured fields, beside its code
        if isinstance(e, TaskError):
            response.update(e.wire_fields())

        # Step 3: a handler's own session refusal is noted for the dispatch
        # (_call_method), which keeps it rather than putting its own in its place
        if isinstance(e, SessionChanged):
            note_refusal(str(e))

        # Step 4: the dispatch writes the server's log line for it
        refusal_log.note(e)
        return response

    async def _call_method(self, message: Dict[str, Any], method_name: str, default_name: str):
        """
        Dispatch one request to its handler; its answer goes only to the principal that sent it (R324).

        ``DAPConn.on_receive`` dispatches every request here (``on_<command>``,
        then ``on_command``), and what this returns is the reply it sends.
        The session (its epoch) and its standing (``session_standing``: who
        it is and what it may do) are read before the handler runs, with no
        await between the dispatch gate (``on_receive``) and this read. When
        another principal holds the connection by the time the handler
        returns (a second ``auth`` signed in someone else, or a ``deauth``
        ended the session, while the handler awaited: the epoch moved AND
        the standing differs), its result, or its failure, whose text may
        name the previous session's objects, is replaced by a
        ``SessionChanged`` refusal (``REPLY_SESSION_CHANGED``). While a
        replacing auth is still ending the old session, the standing that
        counts is its successor's (``types.holding_standing``): the old identity
        is installed until then, but the new principal's auth is accepted.

        Not another principal, so the reply goes out:

        - a second ``auth`` refreshing the same person's token with the same
          rights (the epoch moved, the standing did not);
        - the server's own refresh of the session in place
          (``TaskServer._refresh_identity``, after a team or org change: the
          standing may differ, the epoch does not move). It is the same
          session, and often the handler's own doing: an account verb that
          changes the caller's teams pushes the caller's new identity
          before it answers. The handlers R324 guards one by one still
          compare the standing for themselves.

        A refusal the handler answered with itself stays: it says what that
        handler did and what stands, which this dispatch cannot know. A
        raised one is noted where it becomes the response
        (``build_exception``); a returned one by its handler
        (``types.note_refusal``).

        ``auth`` and ``deauth`` are not checked: they change the session
        themselves, and their reply is the session they install or end.
        Nor is a command whose handler answers a changed session by a ruling
        of its own (``OWN_ANSWER_COMMANDS``).

        A handler that sends its own reply and returns None (``on_launch``)
        checks the session itself before it sends (R314); there is nothing
        here to withhold.

        Args:
            message: The DAP request.
            method_name: The handler tried first (``on_<command>``).
            default_name: The fallback handler (``on_command``).

        Returns:
            ``(handled, response)`` as ``DAPBase._call_method`` answers them,
            the response replaced by the refusal once another principal
            holds the connection.
        """
        # Step 1: a command that changes the session answers for the session it
        # leaves in place; one with a ruling of its own answers by that ruling
        command = message.get('command')
        if command in SESSION_COMMANDS or command in OWN_ANSWER_COMMANDS:
            return await super()._call_method(message, method_name, default_name)

        # Step 2: the session and its standing before the handler's first
        # await, and the refusals it builds itself, collected for this dispatch alone
        epoch = getattr(self, '_session_epoch', 0)
        account = getattr(self, '_account_info', None)
        standing = session_standing(account)
        with handler_refusals() as refusals, refusal_log.noted() as errors:
            handled, response = await super()._call_method(message, method_name, default_name)

        # Step 2b: a refused call leaves one line in the server's log, on the caller's own connection only
        if errors:
            refusal_log.write(self, message, account, errors[-1])

        # Step 3: nothing to withhold, or the handler's own refusal, which stays
        if response is None or refusals:
            return handled, response

        # Step 4: an auth or a deauth replaced the session, and another
        # principal (or no one) holds the connection, or will once a replacing
        # auth's end of the old session is done: the reply goes to no one
        if getattr(self, '_session_epoch', 0) != epoch and holding_standing(self) != standing:
            self.debug_message(f'The reply to {command!r} was withheld: the session changed')
            response = self.build_exception(message, SessionChanged(REPLY_SESSION_CHANGED))
        return handled, response

    async def send(self, message: Dict[str, Any]) -> None:
        """
        Send a DAP message over the transport layer, updating outbound message metrics.

        Increments the outbound message counter and refreshes the last-activity
        timestamp before delegating to the parent DAPConn send implementation.
        This ensures dashboard metrics remain accurate for every message sent.

        This is the single outbound seam of the connection, and the outbound
        protocol-1 guard: a protocol-1 connection receives the 1.x spellings
        beside the server's own (``legacy_wire.encode``).

        Args:
            message (Dict[str, Any]): The fully-formed DAP message dict to transmit.
                Must be JSON-serialisable; encoding is handled by the transport layer.
        """
        # Increment outbound message counter for dashboard metrics
        self._messages_out += 1
        # Update last activity timestamp so idle-time tracking stays accurate
        self._last_activity = time.time()

        # Offload large successful rrext_log segment chunk responses (freshly constructed
        # immutable primitives) to a worker thread so multi-megabyte JSON serialization does
        # not stall unrelated clients on the event loop (R14-C07-05-b2). Re-check R324
        # session standing after the await so a deauth or principal change mid-encode
        # never leaks the prior session's log chunk onto the wire.
        body = message.get('body')
        if (
            message.get('type') == 'response'
            and message.get('command') == 'rrext_log'
            and message.get('success') is True
            and isinstance(body, dict)
            and isinstance(body.get('data'), str)
            and len(body['data']) >= 65536
        ):
            transport = getattr(self, '_transport', None)
            debug_on = getattr(transport, '_debug_protocol_on', None)
            if (
                transport is not None
                and inspect.iscoroutinefunction(getattr(transport, 'send_text_raw', None))
                and 'send' not in getattr(transport, '__dict__', {})
                and not (callable(debug_on) and debug_on())
            ):
                epoch = getattr(self, '_session_epoch', 0)
                standing = holding_standing(self)

                def _encode_log_response(target_proto: int) -> str:
                    out = run_log_seal.backstop(message)
                    if target_proto == 1:
                        out = legacy_wire.encode(out)
                    return json.dumps(out)

                for _ in range(2):
                    proto = self._protocol
                    text = await asyncio.to_thread(_encode_log_response, proto)
                    if getattr(self, '_session_epoch', 0) != epoch and holding_standing(self) != standing:
                        self.debug_message("The reply to 'rrext_log' was withheld: the session changed")
                        refusal = self.build_exception(
                            {'seq': message.get('request_seq'), 'command': message.get('command')},
                            SessionChanged(REPLY_SESSION_CHANGED),
                        )
                        if self._protocol == 1:
                            refusal = legacy_wire.encode(refusal)
                        await super().send(refusal)
                        return
                    if self._protocol == proto:
                        await transport.send_text_raw(text)
                        return

        # An expired key's events stop at once, while its sign-out waits for a new sign-in under way
        if isinstance(message, dict) and message.get('type') == 'event' and self._credential_expired():
            return

        # No client ever receives a sealed span's token (run_log_seal): every reader serves one as ``***``, and this
        # is the last check, for a path that does not; the message is the same object when it holds none
        message = run_log_seal.backstop(message)
        # A 1.x client reads the old field spellings: add them at the edge
        if self._protocol == 1:
            message = legacy_wire.encode(message)
        # Delegate to the parent transport send implementation
        await super().send(message)

    async def send_prepared_event(self, prepared: Any) -> None:
        """
        Send a pre-serialized broadcast DAP event without repeating backstop/json.dumps.

        Falls back to ``send_event()`` whenever debug protocol logging is active,
        the transport lacks ``send_text_raw``, or a test overrode ``send``/``send_event``.
        """
        if self._credential_expired():
            return
        transport = getattr(self, '_transport', None)
        debug_on = getattr(transport, '_debug_protocol_on', None)
        if (
            transport is not None
            and inspect.iscoroutinefunction(getattr(transport, 'send_text_raw', None))
            and 'send' not in getattr(transport, '__dict__', {})
            and not (callable(debug_on) and debug_on())
            and type(self).build_event is DAPConn.build_event
            and 'build_event' not in self.__dict__
            and type(self).send_event is DAPConn.send_event
            and 'send_event' not in self.__dict__
            and type(self).send is TaskConn.send
            and 'send' not in self.__dict__
        ):
            self._messages_out += 1
            self._last_activity = time.time()
            encode_wire = legacy_wire.encode if self._protocol == 1 else None
            text = prepared.render(self._protocol, self._next_seq(), encode_wire=encode_wire)
            await transport.send_text_raw(text)
            return
        if prepared.control is None and prepared.control_id == '':
            await self.send_event(prepared.event_name, body=prepared.body)
        else:
            await self.send_event(prepared.event_name, id=prepared.control_id, body=prepared.body)

    async def on_receive(self, message: Optional[Dict[str, Any]] = None) -> None:
        """
        Intercept DAP dispatch: allow auth and rrext_public_* commands
        before authentication; reject everything else until authenticated.

        The rrext_public_* prefix convention lets public commands (catalog
        browsing, server probe) bypass auth without maintaining a whitelist.

        This is the single inbound seam of the connection, and the inbound
        protocol-1 guard: a protocol-1 connection's requests are renamed to
        the server's spellings (``legacy_wire.decode``) before any handler
        sees them.
        """
        if message is None:
            message = {}
        # A 1.x client writes the old field spellings: rename them at the edge
        if self._protocol == 1:
            message = legacy_wire.decode(message)
        self._messages_in += 1
        self._last_activity = time.time()
        cmd = message.get('command', '')

        # auth and rrext_public_* commands are allowed before authentication
        if message.get('type') == 'request' and (cmd == 'auth' or cmd.startswith('rrext_public_')):
            await super().on_receive(message)
            return

        if not self._authenticated:
            # Send an error and schedule disconnect
            err = self.build_error(message, 'Not authenticated')
            await self.send(err)
            self._transport.disconnect()
            return

        # An expired key is refused at its next use, as a new connection with it is
        if self._credential_expired():
            # Taken before the send: a new sign-in that lands during it is not the one that expired
            expired = self._account_info
            await self.send(self.build_error(message, 'The API key has expired'))
            await self.sign_out_identity(expired)
            return

        # A stream frame is an event, so nothing answers it.
        # It runs as the write it is, by the same handler and the same checks
        if message.get('type') == 'event' and message.get('event') == STREAM_EVENT:
            await self._on_write_stream(message)
            return

        # A replacing auth is ending the previous session: nothing is served
        # under the old identity (it could re-create the monitors and handles
        # being cleared) and nothing is created for the new one until the
        # switch completes. The caller retries; the connection is kept.
        if self._session_transition:
            await self.send(self.build_error(message, 'Session is changing; retry'))
            return

        # Endpoints-scoped keys may only send their allow-listed commands.
        # Checked on the same ``command`` string DAPConn turns into
        # ``on_<command>``, before any handler is looked up.
        allowed = scoped_key_commands(self._account_info)
        if allowed is not None:
            if message.get('type') != 'request':
                # Nothing but requests is dispatched; do not forward the rest.
                return
            if not isinstance(cmd, str) or cmd not in allowed:
                refused = 'Command not permitted for an API key with an endpoints scope'
                refusal_log.write(self, message, self._account_info, PermissionError(refused))
                await self.send(self.build_error(message, refused))
                return

        await super().on_receive(message)

    async def _on_write_stream(self, message: Dict[str, Any]) -> None:
        """
        Forward one frame of a pipe's stream: a write that is sent as an event and has no reply.

        The frame is dispatched as an
        ``rrext_process`` request with the subcommand ``write_stream``, so the
        control lookup, the session checks, the pipe's ownership check and the
        caller stamp are the ones every data frame gets (``on_rrext_process``);
        only the forward differs (an event to the task, ``_forward``). Nothing
        is kept per pipe and nothing is put in order here: every frame names
        its place in the stream (``streamSeq``) and the task orders them.

        A frame refused here never reaches the task, and nothing tells the
        client: an event has no answer, and nothing is kept here to give it
        later. What refuses a frame nearly always refuses the pipe's next
        acknowledged ``write`` too (the same checks run on it). Where it does
        not, the task fails that write once it has waited on the missing frame
        for ``STREAM_GAP_SECONDS`` (``DataConn._write``).

        Args:
            message: The ``rrext_write_stream`` event; its fields are in ``body``.
        """
        body = message.get('body')
        body = dict(body) if isinstance(body, dict) else {}
        request = {
            'type': 'request',
            'seq': message.get('seq'),
            'command': 'rrext_process',
            'arguments': {**body, 'subcommand': 'write_stream'},
        }

        # What a request is refused for before its handler runs refuses the frame too
        allowed = scoped_key_commands(self._account_info)
        if self._session_transition:
            refused = 'Session is changing; retry'
        elif allowed is not None and 'rrext_process' not in allowed:
            refused = 'Command not permitted for an API key with an endpoints scope'
        else:
            _handled, response = await self._call_method(request, 'on_rrext_process', 'on_command')
            refused = None
            if response is not None and self.did_fail(response):
                refused = response.get('message') or 'A stream frame was refused'

        if refused:
            self.debug_message(f'A stream frame was refused: {refused}')

    async def on_auth(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP auth command: validate credential and return ConnectResult on success.
        An empty credential deauthenticates the connection.

        Also enforces ``CONST_AUTH_MAX_ATTEMPTS_PER_CONN`` — once the per-connection
        auth attempt count exceeds the cap, further auth requests are rejected and
        the connection is scheduled for disconnect. Successful auth does not reset
        the counter: the cap is a per-connection lifetime limit.

        The login also negotiates the wire protocol (``_negotiate_protocol``):
        a ``protocol`` this server does not speak is refused with
        ``TASK_VERSION_MISMATCH`` before the credential is looked at, and the
        connection is scheduled for disconnect.
        """
        args = request.get('arguments') or {}

        # Count every call (including empty/deauth and re-auth) toward the cap.
        self._auth_attempts += 1
        if self._auth_attempts > CONST_AUTH_MAX_ATTEMPTS_PER_CONN:
            err = self.build_error(request, 'Too many authentication attempts')
            await self.send(err)
            self._transport.disconnect()
            return

        # Negotiate the wire protocol before anything else: a client this
        # server cannot talk to is told so, whatever its credential is
        try:
            protocol = self._negotiate_protocol(args)
        except TaskError as e:
            err = self.build_exception(request, e)
            await self.send(err)
            self._transport.disconnect()
            return

        # Session transitions run one at a time: an auth that arrives while a
        # previous session is being ended waits for that cleanup to finish
        async with self._session_lock:
            credential = args.get('auth') or ''

            result = await self._server._server.authenticate_credential(credential)
            if isinstance(result, tuple):
                error_code, error_message = result
                await self._server.broadcast_server_event(
                    EVENT_TYPE.DASHBOARD,
                    {
                        'event': 'apaevt_dashboard',
                        'body': {
                            'action': 'auth_failed',
                            'timestamp': time.time(),
                            'connectionId': self.get_connection_id(),
                            'reason': error_message,
                            'code': error_code,
                        },
                    },
                    # Whose sign-in failed is nobody's account: an operator's event
                    operator=True,
                )

                # Send an error message
                err = self.build_error(request, error_message)
                await self.send(err)

                # Schedules the disconnect after we return
                self._transport.disconnect()
                return

            # A replacement identity on a live connection ends the previous
            # session first: its handles, monitors and debugger attachments are
            # owned by the connection, so they would otherwise pass to the new
            # identity. The connection already gave up its unauthenticated slot
            # when that session began, so the slot is released only on a first
            # authentication.
            replacing = self._authenticated
            if replacing:
                try:
                    ended = await self._end_session(replacing=True, successor=result)
                    self._account_info = result
                    # A data open of the ending session answered while its end
                    # awaited is recorded after the first sweep: a second one,
                    # with no await since the new identity went in, closes it
                    # too, and nothing of the new session is open yet (R324)
                    if ended:
                        try:
                            self._close_session_pipes()
                        except Exception as e:
                            self.debug_message(f'Error closing data pipes after the session changed: {e}')
                finally:
                    # The successor is installed (or the switch failed): the
                    # installed identity's standing counts again
                    self._session_transition = False
                    self._replaced_by = None
            else:
                self._account_info = result
            self._authenticated = True
            self._watch_expiry()
            if not replacing:
                self._server.release_unauthed_slot(self._client_ip)

            # Capture optional client identification from auth arguments
            if args.get('clientName'):
                self._client_info['name'] = str(args['clientName'])
            if args.get('clientVersion'):
                self._client_info['version'] = str(args['clientVersion'])

            # The session speaks the protocol its login negotiated: from here
            # the two guards (on_receive, send) translate for protocol 1
            self._protocol = protocol

            # Notify dashboard subscribers
            await self._server.broadcast_server_event(
                EVENT_TYPE.DASHBOARD,
                {
                    'event': 'apaevt_dashboard',
                    'body': {
                        'action': 'connection_added',
                        'timestamp': time.time(),
                        'connectionId': self.get_connection_id(),
                        'clientName': self._client_info.get('name'),
                        'clientVersion': self._client_info.get('version'),
                        # Which wire protocol the login negotiated: the count
                        # of protocol-1 logins decides when the translator goes
                        'protocol': self._protocol,
                        'clientId': self._account_info.userId if self._account_info else None,
                    },
                },
                user_id=self._account_info.userId,
            )

            # Apps are already populated in AccountInfo by the account service
            # (desktop apps with full manifest + subscription status).
            # An account push during the broadcast above installed a newer
            # identity before it was sent, and may reach the client before this
            # answer: the answer carries the same account, so the client ends on
            # it whatever it does with the push. What only this login knows
            # stays this login's: its token, and whether it created the user
            # (a rebuilt account cannot tell; the shell reads it off this answer)
            current = self._account_info
            installed = current if current is not None and current.userId == result.userId else result
            body = installed.to_connect_result()
            if installed is not result:
                body['userToken'] = result.userToken
                body['isNewUser'] = result.isNewUser
            # The answer names what this server does beyond the protocol's base:
            # an SDK sends a one-frame request, and drops its per-pipe SSE
            # subscription, only to a server that says it runs them
            body['serverFeatures'] = list(CONST_SERVER_FEATURES)
            return self.build_response(request, body=body)

    @staticmethod
    def _negotiate_protocol(args: Dict[str, Any]) -> int:
        """
        Decide the wire protocol of a login from its ``protocol`` argument.

        A 1.x SDK sends no ``protocol``: that is protocol 1, served through
        ``legacy_wire`` while ``CONST_ACCEPT_PROTOCOL_1`` is on. The integer
        ``CONST_WIRE_PROTOCOL`` is this server's own protocol. Every other
        value, and a missing one once protocol 1 is no longer accepted, is
        refused.

        Args:
            args: The login arguments.

        Returns:
            int: 1 or ``CONST_WIRE_PROTOCOL``.

        Raises:
            TaskError: ``TASK_VERSION_MISMATCH`` with ``serverProtocol`` and
                ``clientProtocol`` (None when the login named none).
        """
        if 'protocol' not in args:
            if CONST_ACCEPT_PROTOCOL_1:
                return 1
            client_protocol = None
        else:
            client_protocol = args['protocol']
            # bool is an int in Python: True must not pass for a number
            if type(client_protocol) is int and client_protocol == CONST_WIRE_PROTOCOL:
                return CONST_WIRE_PROTOCOL

        named = 'no protocol' if client_protocol is None else f'protocol {client_protocol!r}'
        raise TaskError(
            TaskError.VERSION_MISMATCH,
            f'This server speaks protocol {CONST_WIRE_PROTOCOL}; the client sent {named}',
            serverProtocol=CONST_WIRE_PROTOCOL,
            clientProtocol=client_protocol,
        )

    async def on_deauth(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP deauth command: clear authentication state.

        Reverts the connection to unauthenticated mode so only
        ``rrext_public_*`` commands are accepted. The WebSocket stays
        open — callers can re-authenticate later via ``auth``. The
        session's subscriptions, debugger attachments and open file-store
        handles end with it (see ``_end_session``).
        """
        async with self._session_lock:
            await self._sign_out_locked()

        return self.build_response(request, body={})

    async def _sign_out_locked(self) -> None:
        """
        Sign the connection out: what a deauth does. The caller holds ``_session_lock``.

        Does nothing on a connection that is not authenticated.
        """
        if not self._authenticated:
            return

        self._stop_expiry_watch()

        # Re-acquire an unauthenticated slot for this IP
        if self._client_ip:
            self._server._unauthed_by_ip[self._client_ip] = self._server._unauthed_by_ip.get(self._client_ip, 0) + 1

        # End the session: identity, subscriptions, attachments, handles
        await self._end_session()

    async def sign_out_identity(self, expected_info: AccountInfo) -> bool:
        """
        Sign the connection out and close it, if it still acts as ``expected_info``.

        For the server, when the account store says the identity a connection
        holds no longer exists (``TaskServer._refresh_identity``): the session
        ends as on a deauth (identity, subscriptions, file-store handles), and
        the socket is closed. The client's reconnect then authenticates again
        or fails authentication, which is how clients already show a
        signed-out user.

        A connection that was signed out or authenticated as someone else in
        the meantime is left alone: the decision was about ``expected_info``.

        Args:
            expected_info: The identity the caller decided on.

        Returns:
            bool: True when this call signed the connection out.
        """
        async with self._session_lock:
            if not self._authenticated or self._account_info is not expected_info:
                return False
            await self._sign_out_locked()
        self._transport.disconnect()
        return True

    def _credential_expired(self) -> bool:
        """Whether the credential this session authenticated with has passed its expiry."""
        ends = getattr(getattr(self, '_account_info', None), 'credentialExpiresAt', None)
        return ends is not None and time.time() >= ends

    def _watch_expiry(self) -> None:
        """
        Sign the connection out when its credential expires, also when it sends nothing (a monitor only listens).

        Called when an identity is installed. The timer reads the identity the
        connection holds when it fires, so a refreshed expiry is followed.
        """
        self._stop_expiry_watch()
        ends = getattr(self._account_info, 'credentialExpiresAt', None)
        if self._closed_for_good or not self._authenticated or ends is None:
            return
        delay = min(max(0.0, ends - time.time()), CONST_EXPIRY_RECHECK_SECONDS)
        self._expiry_timer = asyncio.get_running_loop().call_later(delay, self._on_expiry_timer)

    def _stop_expiry_watch(self) -> None:
        """Forget the timer of ``_watch_expiry``."""
        if self._expiry_timer is not None:
            self._expiry_timer.cancel()
            self._expiry_timer = None

    def _on_expiry_timer(self) -> None:
        """The timer fired: sign out an expired session, or look again later."""
        self._expiry_timer = None
        if not self._credential_expired():
            self._watch_expiry()
            return
        self._expiry_sign_out = asyncio.ensure_future(self.sign_out_identity(self._account_info))

    async def on_closing(self) -> None:
        """Close data pipes this connection opened as soon as the socket stops, before handlers drain."""
        self._closed_for_good = True
        self._stop_expiry_watch()
        try:
            self._close_session_pipes()
        except Exception as e:
            self.debug_message(f'Error closing data pipes on connection close: {e}')

    async def _end_session(self, replacing: bool = False, successor: Optional[AccountInfo] = None) -> bool:
        """
        End the connection's current session: on deauth, and on an auth that
        replaces the identity of a live connection.

        Args:
            replacing: True when a new identity is about to be installed on
                this same connection. The connection then enters a transition:
                the dispatch gate answers every request with "Session is
                changing; retry" and keeps the socket, so the old identity can
                neither be served nor re-create what is being cleared, and the
                socket is not dropped. The caller clears the transition once
                the new identity is installed. On deauth the identity is
                cleared first instead.
            successor: On a replacing auth, the identity about to be
                installed: whether it is another principal decides whether
                the session's data pipes close (R324).

        Everything the session acquired on the socket is owned by the
        connection rather than the identity, so whatever is left behind would
        be usable by whoever authenticates next: every monitor is dropped,
        the data pipes it opened are closed when no one or another principal
        follows it (R324), and so are its open file-store handles.

        A refresh of the same person's token with the same rights
        (``session_standing`` equal) is the same principal: its data pipes
        and file-store handles stay open, so a long stream or a store read
        goes on across it.

        A disconnect does not come here (``TaskServer._dapbase_on_disconnected``).

        The caller holds ``_session_lock``, so no new session can start until
        this cleanup has finished.

        Returns:
            True when the session's pipes and handles were closed (deauth, or
            another principal follows), so a replacing auth sweeps the pipes
            once more after installing the new identity.
        """
        # Step 1: whether the pipes end with the session, read before the
        # identity is cleared: on deauth always, on a replacing auth only for
        # another principal (another person, org, or fewer rights)
        close_pipes = not replacing or session_standing(successor) != session_standing(self._account_info)

        # Step 2: end the session before the first await. The transport
        # dispatches requests concurrently: on deauth, clearing the identity
        # makes the dispatch gate refuse every request that arrives from here
        # on; on a replacing auth the old identity stays until the new one is
        # installed, so an in-window request is served rather than dropped.
        # Either way the epoch bump lets a store open still in flight see,
        # when it resumes, that its session ended (StoreCommands._store_fs_open).
        # On a replacing auth the successor is named now too: a handler of the
        # old session that answers during an await below (the handles' close)
        # is judged by who holds the connection once this ends, so its reply
        # goes to no one when that is another principal (_call_method), and
        # an open answered then closes its own pipe (DataCommands Step 5, R324)
        if replacing:
            self._session_transition = True
            self._replaced_by = session_standing(successor)
        else:
            self._authenticated = False
            self._account_info = None
        self._session_epoch += 1

        # Step 3: drop every subscription made under the ending session.
        # Event delivery filters by the session's account, so one retained
        # past it would keep receiving: a '*' monitor would get every server
        # event (no account left to scope it)
        self._monitors.clear()

        # Step 4: close the data pipes the session opened (R324), before the
        # first await. Their records live on the callers' controls, not on the
        # socket, so one left open would outlive the session that opened it,
        # its id known to no one who holds the connection now: each is retired
        # as a binding that did not complete, its usage billed to the session
        # that opened it (DataCommands._close_session_pipes)
        if close_pipes:
            try:
                self._close_session_pipes()
            except Exception as e:
                self.debug_message(f'Error closing data pipes on session end: {e}')

        # Step 5: close the session's file-store handles, as disconnect does,
        # under the same rule as its pipes: a same-person refresh keeps them,
        # so a store read across it goes on (R324, Status's ruling). A write
        # handle the session left open is discarded, as on disconnect: the
        # file keeps its previous content
        if close_pipes:
            try:
                await self._server.store.close_all_handles(self._connection_id, discard=True)
            except Exception as e:
                self.debug_message(f'Error closing file handles on session end: {e}')
        return close_pipes

    def has_permission(self, perm: Union[list, str]) -> bool:
        """Check if the user holds the permission on ANY of their membership teams.

        The visibility model: what a session may see/do ambiently is the
        UNION of its team memberships — the resolver expands org.admin, and
        the sys.admin/internal superusers pass outright (they may hold no
        membership rows at all). The session's devTeam carries NO
        authorization meaning: it exists for the billing of sent pipelines and
        the run's team layer only. Commands that target a SPECIFIC object
        use verify_team_permission against the addressed team instead.

        The deploy dispatch's synthetic identities are unchanged by the union:
        their organization carries exactly the run's one team.
        """
        if not self._account_info:
            return False
        if isinstance(perm, str):
            perm = [perm]
        # Superusers hold everything regardless of memberships (mirrors
        # resolve_team_permissions' rule, which the loop below can never
        # reach when the membership list is empty).
        sys_perms = getattr(self._account_info, 'sysPermissions', []) or []
        if 'sys.admin' in sys_perms or 'internal' in sys_perms:
            return True
        org = getattr(self._account_info, 'organization', None) or {}
        teams = org.get('teams') if isinstance(org, dict) else getattr(org, 'teams', None)
        for team in teams or []:
            team_id = team.get('id') if isinstance(team, dict) else getattr(team, 'id', None)
            if not team_id:
                continue
            try:
                perms = resolve_team_permissions(self._account_info, team_id)
            except PermissionError:
                continue
            if any(p in perms for p in perm):
                return True
        return False

    def verify_permission(self, perm: str) -> None:
        """Raise PermissionError if the authenticated user lacks the given permission."""
        if not self.has_permission(perm):
            raise PermissionError(f'Permission {perm!r} denied')

    def request_context(self) -> 'RequestContext':
        """Build the per-request identity context from connection state.

        MERGE NOTE (feat/alb): this is the PRE-alb local builder. feat/alb
        constructs the ctx once in on_receive (_build_request_context, which
        also honours orchestrator-forwarded ``arguments._ctx``) and passes it
        into every on_* handler. When feat/alb lands: replace calls to this
        helper with the handler's ``ctx`` parameter and delete this method.
        """
        return RequestContext(
            account_info=self._account_info,
            conn_id=str(self._connection_id),
            source='local',
        )

    def verify_team_permission(self, team_id: str, perm: str) -> None:
        """Raise PermissionError unless the user holds ``perm`` on the GIVEN team.

        The counterpart to verify_permission (which resolves the UNION of
        the caller's memberships): use this whenever a command targets an object
        that belongs to a SPECIFIC team — executing onto a team, touching a
        team's deployment, reading a team's logs. ``sys.admin`` bypasses, the
        same as the get_task path. A team outside the caller's org resolves to
        no permissions and is denied — indistinguishable from a real team the
        caller cannot access (no existence leak).
        """
        # Step 1: an unauthenticated connection can hold no permissions.
        if not self._account_info:
            raise PermissionError('Not authenticated')

        # Step 2: platform admins bypass team scoping (parity with get_task).
        if 'sys.admin' in (self._account_info.sysPermissions or []):
            return

        # Step 3: resolve the caller's permissions ON THAT team (returns []
        # for unknown/foreign teams rather than raising — uniform denial).
        perms = resolve_task_permissions(self._account_info, team_id)
        if not perms:
            raise PermissionError(f'Access denied: no permissions for team {team_id!r}')
        if perm not in perms:
            raise PermissionError(f'Permission {perm!r} denied for team {team_id!r}')

    async def resolve_org_for_team(self, team_id: str) -> str:
        """Resolve the org id that owns ``team_id`` for task registration.

        Fast path: the caller's own membership (their single org). Callers
        that pass verify_team_permission WITHOUT membership — sys.admin, and
        internal via resolve_task_permissions — fall through to the account
        backend so the task is registered with the team's REAL org: an empty
        orgId would otherwise travel in the task file as trusted identity and
        anchor org-scoped storage/secrets to nothing.

        Args:
            team_id: The team the task is being registered under.

        Returns:
            The owning organization id (never empty).

        Raises:
            PermissionError: The team's org cannot be resolved (unknown team,
                or a backend without team records) — uniform denial message.
        """
        # Deferred import: ai.account instantiates the Account singleton on
        # import; task_conn is imported during bootstrap before it is ready.
        from ai.account import account

        # Membership fast path — but do NOT return from inside the loop: a
        # membership record whose org carries no id must still fall through
        # to the backend lookup and the single empty-org guard below, or an
        # empty orgId would ride the task file as trusted identity again.
        org = self._account_info.organization if self._account_info else None
        org_id = ''
        if isinstance(org, dict) and any(t.get('id') == team_id for t in org.get('teams', [])):
            org_id = org.get('id') or ''
        if not org_id:
            try:
                team = await account.get_team(team_id)
                org_id = (team or {}).get('orgId') or ''
            except Exception:
                org_id = ''
        if not org_id:
            # Unknown team / OSS backend without team records: deny with the
            # SAME message as the permission check (no existence leak).
            raise PermissionError(f'Access denied: no permissions for team {team_id!r}')
        return org_id

    def require_zitadel_auth(self) -> None:
        """Verify the connection is authenticated and not waitlisted."""
        if not self._authenticated or not self._account_info:
            raise PermissionError('Not authenticated')
        if self._account_info.waitlisted:
            raise PermissionError('Account is waitlisted')

    def verify_plans(self, account_info: AccountInfo, pipeline: Dict[str, Any]) -> bool:
        """
        Validate the user has the correct plan for a pipeline.

        Args:
            account_info (AccountInfo)
            pipeline (Dict[str, Any])

        Raises:
            PermissionError: If account info does not contain the required pipeline plans
        """
        valid_plan = AccountPipelineValidation().validate(account_info, pipeline)

        if not valid_plan:
            raise PermissionError('Invalid account plan for pipeline')

        return True

    def get_token_slot(self, request: Dict[str, Any]) -> str:
        """
        Read a command request's token slot.

        Clients send the control id (plan section 1) in ``arguments.token``,
        the slot that once carried a task token; the verbs that also take an
        address (a standalone ``tool`` borrow, a monitor subscription) tell
        the two apart by shape. No credential type locks a connection to a
        task: every request names its control and is authorized against it.

        Args:
            request (Dict[str, Any]): The command request.

        Returns:
            str: The token slot as sent (checked by the lookup).

        Raises:
            PermissionError: The connection is not authenticated.
        """
        if not self._account_info:
            raise PermissionError('Not authenticated')
        args = request.get('arguments') or {}
        return args.get('token') or ''

    def get_control(self, request: Dict[str, Any], permissions: str = '') -> 'TaskControl':
        """
        The control a command request names by its id, under this connection's account.

        ONE path for every control-addressed command (send/pipe, terminate,
        status, pipeline, restart, the profiler): the control id from the
        token slot, the request's account and the required permission go
        through ``TaskServer.control_by_id``, which re-checks the caller on
        EVERY call (the owner, team membership, sys.admin) and enforces a
        scoped key's endpoints. An address in the slot is refused: a name is
        resolved by ``TaskServer.resolve_target`` for ``submit()`` and for the
        frames that start a binding (a data ``open``, a standalone ``tool``
        borrow), whose answer carries the control id (plan section 1).

        Args:
            request (Dict[str, Any]): The command request.
            permissions (str): The permission the command needs.

        Returns:
            TaskControl: The control.

        Raises:
            PermissionError: Unauthenticated, not a control id, not the
                caller's control, no permission, or outside the key's
                endpoints scope.
        """
        return self._server.control_by_id(self.get_token_slot(request), self._account_info, permissions or None)

    def get_task(self, request: Dict[str, Any], permissions: str = '') -> 'TaskEngine':
        """
        Retrieve the task instance a command request addresses.

        Args:
            request (Dict[str, Any]): The command request (the control id in ``arguments.token``).
            permissions (str): The permission the command needs.

        Returns:
            TaskEngine: The engine the control holds.

        Raises:
            PermissionError: As ``get_control``.
        """
        return self.get_control(request, permissions).task

    def get_connection_id(self) -> int:
        """
        Retrieve the unique identifier for this DAP connection.

        This identifier is used for connection tracking, logging, and debugging
        purposes. It remains constant throughout the connection lifecycle.

        Returns:
            int: The unique connection identifier assigned during initialization
        """
        return self._connection_id

    async def on_command(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Reject any DAP command this connection has no handler for.

        DAPConn dispatches ``on_{command}`` first and falls back here. Without
        this method the fallback in ``dap_conn.on_receive`` builds a default
        SUCCESS response, so a command that went nowhere would look like it
        worked — a misspelled ``rrext_*`` in a script, or a stale client still
        sending the removed debugger commands, would both get ``success: true``.

        Args:
            request (Dict[str, Any]): The unhandled DAP request

        Returns:
            Dict[str, Any]: An error response naming the command
        """
        command = request.get('command', '')
        return self.build_error(request, f'Unsupported command: {command}')

    async def on_rrext_identify(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Update the client display name for this connection.

        Allows clients to refine their identity after auth — e.g. when an
        app plugin loads and wants to show "Cloud Shell-UI — rocketride.pipeBuilder"
        instead of the generic "Cloud Shell-UI".

        Args:
            request: DAP request with ``arguments.clientName`` (str).

        Returns:
            Acknowledgement with the new name.
        """
        args = request.get('arguments', {})
        new_name = args.get('clientName')
        if new_name and isinstance(new_name, str):
            self._client_info['name'] = new_name
            # Notify dashboard so the monitor UI updates in real time
            await self._server.broadcast_server_event(
                EVENT_TYPE.DASHBOARD,
                {
                    'event': 'apaevt_dashboard',
                    'body': {
                        'action': 'connection_updated',
                        'timestamp': time.time(),
                        'connectionId': self.get_connection_id(),
                        'clientName': new_name,
                    },
                },
                user_id=self._account_info.userId if self._account_info else None,
            )
        return self.build_response(request, body={'clientName': self._client_info.get('name')})

    async def on_rrext_ping(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP ping/ping.

        Args:
            request (Dict[str, Any]): Ping request

        Returns:
            Dict[str, Any]: PONG!

        Raises:
            Exception: If task creation or execution startup fails
        """
        # Confirm successful task execution startup
        return self.build_response(request, body={'pong': True})
