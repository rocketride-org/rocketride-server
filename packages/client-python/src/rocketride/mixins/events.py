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
Event Handling and Real-time Notifications for RocketRide Client.

This module provides event handling capabilities for receiving real-time notifications
from RocketRide operations. Monitor pipeline progress, file uploads, processing status,
and other system events as they happen.

Key Features:
- Real-time event notifications from server
- Progress tracking for long-running operations
- Connection status events
- Custom event handlers for different event types
- Integration with VS Code debugging for development

Usage:
    # Define event handlers
    async def handle_upload_progress(event):
        body = event['body']
        if body['action'] == 'write':
            progress = (body['bytes_sent'] / body['file_size']) * 100
            print(f"Upload progress: {progress:.1f}%")

    # Create client with event handling
    client = RocketRideClient("ws://localhost:8080", "your_api_key", on_event=handle_upload_progress)

    # Subscribe to specific event categories
    await client.set_events(token, ['SUMMARY', 'TASK'])
"""

import asyncio
import json
import sys
import warnings
from typing import Callable, Dict, Any, Optional, List
from ..core import DAPClient
from ..types import EventCallback, ConnectCallback, ConnectErrorCallback, DisconnectCallback

# The first wait, in seconds, before a refused monitor restore is asked for
# again; it doubles on each refusal
_MONITOR_RESTORE_RETRY_FIRST = 1.0

# The longest wait, in seconds, between two asks for a refused monitor restore
_MONITOR_RESTORE_RETRY_MAX = 30.0

# How many times a refused monitor restore is asked for again before the SDK
# gives up until the next login: after 1, 2, 4, 8, 16 and 30 s
_MONITOR_RESTORE_RETRY_ATTEMPTS = 6

# The refusal codes that asking again cannot change: the caller may not
# watch what the key names (TASK_PERMISSION_DENIED, F67: no such control, not
# the caller's, a team or org it may not watch, a missing task.monitor), the
# key names no registered run (TASK_NOT_REGISTERED), or the key itself is
# malformed (TASK_INVALID_ARGUMENT). Any other refusal is told from a passing
# failure only by the attempt limit.
_MONITOR_RESTORE_FINAL_CODES = frozenset({'TASK_PERMISSION_DENIED', 'TASK_NOT_REGISTERED', 'TASK_INVALID_ARGUMENT'})

# The registry string of a key whose token is a control id. Control ids
# are random and never reused, so a permission refusal for one never changes on
# that connection. Any other key (an address in the token slot, the wildcard, a
# project key) resolves afresh each time, and its permission refusal can pass:
# the run that answers may change, as when the caller's own run starts. Its
# refusal is asked for again within the attempt limit, then reported as one
# that ran out. TASK_PERMISSION_DENIED is final only for a control-id key.
_MONITOR_CONTROL_KEY_PREFIX = 't:=control/'

_MONITOR_TOKEN_KEYS = frozenset({'token'})
_MONITOR_PROJECT_KEYS = frozenset({'project_id', 'source', 'pipe_id', 'team_id', 'run_kind', 'version'})
_MONITOR_KEY_HINTS = {
    'pipeId': 'pipe_id',
    'projectId': 'project_id',
    'teamId': 'team_id',
    'runKind': 'run_kind',
}


class _MonitorRetry:
    """One key's pending restore retry: its stop signal and the task that asks."""

    def __init__(self, generation: int) -> None:
        """Make a retry for one restore generation; the task is attached once it starts."""
        self.generation = generation
        self.stop = asyncio.Event()
        self.task: Optional['asyncio.Task[None]'] = None


class _SetEventsJournal:
    """
    What changed one key while a set_events replacement of it was in flight.

    A refused replacement replays these onto the subscription it found, so
    that subscription stands again with the changes made since.
    """

    def __init__(self) -> None:
        """Start an empty journal."""
        # (type, the add call whose reference the remove gave up or None, whether that add had landed)
        self.removals: List[tuple] = []
        # add_monitor calls refused, and calls answered with success, since the replacement began
        self.refused: set = set()
        self.landed: set = set()
        # A clear_all_monitors ran: the found subscription is gone for good
        self.cleared = False


class _SetEventsTurn:
    """One key's set_events lock, the replacements running or waiting on it, and the running one's journal."""

    def __init__(self) -> None:
        """Make an unused turn."""
        self.lock = asyncio.Lock()
        self.users = 0
        self.journal: Optional[_SetEventsJournal] = None


class EventMixin(DAPClient):
    """
    Provides real-time event handling for the RocketRide client.

    This mixin adds the ability to receive and handle real-time events from
    the RocketRide server, including pipeline progress, upload status, processing
    updates, and connection events.

    Event handling allows you to:
    - Monitor progress of long-running operations
    - Respond to status changes in real-time
    - Provide user feedback during processing
    - Handle connection issues gracefully
    - Debug operations with detailed event logs

    Events are delivered asynchronously as they occur on the server, allowing
    your application to remain responsive while operations are running.

    This is automatically included when you use RocketRideClient, and you can
    configure event handlers when creating the client or call set_events()
    to subscribe to specific event types.
    """

    def __init__(
        self,
        **kwargs,
    ):
        """
        Initialize event handling with optional callback functions.

        Args:
            **kwargs: Configuration including optional event callbacks:
                - on_event: Function to handle general events
                - on_connected: Function called when connected to server
                - on_disconnected: Function called when disconnected
                - on_connect_error: Function called when a connection attempt fails (persist mode)
        """
        super().__init__(**kwargs)
        self._caller_on_event: Optional[EventCallback] = kwargs.get('on_event', None)
        self._caller_on_connected: Optional[ConnectCallback] = kwargs.get('on_connected', None)
        # Whether the caller was told of this connection (its on_connected
        # ran, or would have with none set): on_disconnected is told only
        # after it, never a disconnect with no connect before it (the
        # TypeScript client's callerConnected)
        self._caller_connected = False
        self._caller_on_disconnected: Optional[DisconnectCallback] = kwargs.get('on_disconnected', None)
        self._caller_on_connect_error: Optional[ConnectErrorCallback] = kwargs.get('on_connect_error', None)
        self._caller_on_protocol_message: Optional[Any] = kwargs.get('on_protocol_message', None)
        self._caller_on_debug_message: Optional[Any] = kwargs.get('on_debug_message', None)
        # Maps a request tree's wire traceId → SSE callback (every SSE body
        # carries it). A pipe slot is reused by the next binding once a pipe
        # closes; a traceId never is, so an event that arrives after its pipe
        # closed never reaches the next pipe opened on the same slot.
        self._sse_pipe_callbacks: Dict[str, Callable] = {}
        # Maps a one-frame request's own number (its DAP seq) → SSE callback.
        # Such a request is answered only when it has run, so its traceId is
        # not known while its events arrive: the server stamps the opener's
        # copy of each with the number the request was sent under (requestSeq)
        self._sse_request_callbacks: Dict[int, Callable] = {}
        # The SDK's own listeners for server events (DVR sessions), heard
        # before the caller's on_event (subscribe_events)
        self._event_subscribers: List[Callable[[Dict[str, Any]], None]] = []
        # The SDK's own listeners for an established connection (DVR
        # sessions), called before the caller's on_connected
        # (subscribe_connected)
        self._connect_subscribers: List[Callable[[], None]] = []
        # Reference-counted monitor subscriptions: key_string → {event_type: ref_count}
        self._monitor_keys: Dict[str, Dict[str, int]] = {}
        # Which add_monitor call each of a key's references belongs to, per
        # type, oldest first (F77): a remove_monitor gives up the oldest
        # reference whose add landed (the oldest of all only when none has),
        # and a refused add_monitor takes back only its own, if a remove has
        # not already. So a refusal takes back its own reference, never one a
        # later add holds, and a remove never strands one.
        # key_string → type → call ids
        self._monitor_adds: Dict[str, Dict[str, List[int]]] = {}
        # The add_monitor calls (in _monitor_adds) whose request was answered
        # with success (F77)
        self._monitor_adds_landed: set = set()
        # One set_events replacement at a time per key: a replacement starts
        # from what the one before it left, so a refused one puts back the
        # subscription that was accepted before it. An entry goes once no
        # replacement for its key is running or waiting
        self._set_events_locks: Dict[str, _SetEventsTurn] = {}
        # The resync tasks _monitor_drained started, held until they finish
        self._monitor_resyncs: set = set()
        # The last add_monitor call id (F77)
        self._monitor_add_id = 0
        # The keys whose restore the server refused after a connect, each
        # waiting to be asked for again: key_string → its retry. One
        # entry per key, so a key never has two retries; a retry whose entry
        # is gone or replaced stops.
        self._monitor_retries: Dict[str, _MonitorRetry] = {}
        # Moved on by every monitor restore and every disconnect; a retry
        # from an older one stops
        self._monitor_restore_generation = 0
        # The monitor session: moved on by logout, the start of a
        # login, a detach and a lost transport. An answer counts only in the
        # session its request was sent in
        self._monitor_session = 0
        # Whether the server accepted this monitor session's login: set
        # by on_connected once the auth is answered with success, before the
        # replay, and cleared whenever the session ends. While it is clear no
        # monitor request goes out (an explicit call records in the registry
        # only, as while disconnected; the next accepted login's replay sends
        # the set): the server ends an unauthenticated socket that sends one.
        # on_connected also runs when the transport connects, before any auth
        self._monitor_session_live = False
        # How many monitor requests each key has sent and not yet had answered
        # in this session, of any kind: an explicit call's (add_monitor,
        # remove_monitor, clear_all_monitors), a restore, a retry or a resync.
        # When the count comes back to zero the key's requests have drained,
        # and _monitor_drained checks it
        self._monitor_in_flight: Dict[str, int] = {}
        # The keys that had two or more requests in flight together since they
        # last drained, in this session. The server may answer such requests in
        # another order than it commits them, so at the drain the last answered
        # set is not trusted and the registry's set goes once (_monitor_drained)
        self._monitor_overlapped: set = set()
        # The type set of the last monitor request each key had answered with
        # success in this session, of any kind: what the server holds for the
        # key, as far as the answers tell. A key with no entry holds nothing;
        # an answer that carried [] removes the entry.
        #
        # It records the last ANSWER, not the last commit: two requests for one
        # key in flight together could be committed in one order and answered
        # in the other. So it is read only when the key's requests have drained
        # (_monitor_drained), and only when no two of them overlapped since the
        # last drain: a lone request's answer is its commit. After an overlap the
        # drain does not trust it (_monitor_overlapped)
        self._monitor_acked: Dict[str, List[str]] = {}

    def debug_message(self, msg: str) -> None:
        """Forward debug messages to the user callback (if set) after internal logging."""
        super().debug_message(msg)
        if self._caller_on_debug_message is not None:
            self._caller_on_debug_message(f'[{self._msg_type}]: {msg}')

    def debug_protocol_enabled(self) -> bool:
        """A caller's ``on_protocol_message`` reads every frame's line, whatever the logging level is."""
        return getattr(self, '_caller_on_protocol_message', None) is not None or super().debug_protocol_enabled()

    def debug_protocol(self, packet: str) -> None:
        """Forward protocol messages to the user callback (if set) after internal logging."""
        super().debug_protocol(packet)
        if self._caller_on_protocol_message is not None:
            self._caller_on_protocol_message(f'[{self._msg_type}]: {packet}')

    def _send_vscode_event(self, event_type: str, body: Dict[str, Any]) -> None:
        """
        Send events to VS Code debugger if available (for development).

        When running in a VS Code debugging session, this automatically
        forwards RocketRide events to the debugger for enhanced development
        experience and troubleshooting.

        Args:
            event_type: The type of event (e.g., 'apaevt_status_upload')
            body: Event data to send to the debugger
        """
        # Set up VS Code integration on first use
        if not self._dap_attempted:
            self._dap_attempted = True

            try:
                # Check if running under VS Code debugger
                if 'pydevd' not in sys.modules:
                    return

                import pydevd  # type: ignore

                if not hasattr(pydevd, 'send_json_message'):
                    return

                # Set up message sending capability
                self._dap_send = pydevd.send_json_message

            except Exception:
                # Not running under debugger - no problem
                pass

        # Send event to VS Code if available
        if self._dap_send:
            custom_event = {
                'type': 'event',
                'event': event_type,
                'body': body,
            }
            self._dap_send(custom_event)

    async def on_connected(self, connection_info: Optional[str] = None) -> None:
        """
        Handle connection established events.

        Called automatically when the client successfully connects to the
        RocketRide server. Resubscribes all active monitors and calls the
        user-provided on_connected callback.

        Args:
            connection_info: Optional connection details (server info, etc.)

        Example:
            async def my_connect_handler(info):
                print(f"Connected to RocketRide server: {info}")

            client = RocketRideClient(uri, auth, on_connected=my_connect_handler)
        """
        # The transport's own connect runs this too, before any auth: only an
        # accepted login lets monitor requests go out
        self._monitor_session_live = bool(getattr(self, '_authenticated', True))

        # Resubscribe all monitor subscriptions after reconnect
        await self._resubscribe_all_monitors()

        # The SDK's own sessions first (the monitors have been asked for
        # again by now; one the server refused is reported and asked for
        # again in the background, R403): a DVR session reads the
        # disk for what was recorded while the connection was down. A
        # listener's failure never reaches the connection or the other
        # listeners, and neither does a failure to report it (the debug
        # channel ends in the caller's own on_debug_message).
        for listener in list(self._connect_subscribers):
            try:
                listener()
            except Exception as e:
                try:
                    self.debug_message(f'Error {e} in a connection subscriber')
                except Exception:
                    pass
            # A listener that ended the connection ends the notification:
            # nothing more is told of a connection that is gone (the
            # TypeScript client does the same)
            if not self.is_connected():
                return

        self._caller_connected = True
        if self._caller_on_connected is not None:
            try:
                await self._call_user(self._caller_on_connected, connection_info)
            except Exception as e:
                self.debug_message(f'Error {e} in user connected event handler')

        await super().on_connected(connection_info)

    async def on_disconnected(self, reason: Optional[str] = None, has_error: bool = False) -> None:
        """
        Handle disconnection events.

        Called automatically when the client disconnects from the RocketRide server,
        either gracefully or due to an error. If you provided an on_disconnected
        callback when creating the client, it will be called with disconnection details.

        Args:
            reason: Optional reason for disconnection
            has_error: True if disconnection was due to error, False for graceful shutdown

        Example:
            async def my_disconnect_handler(reason, has_error):
                if has_error:
                    print(f"Connection lost: {reason}")
                else:
                    print("Disconnected gracefully")

            client = RocketRideClient(uri, auth, on_disconnected=my_disconnect_handler)
        """
        # The next connect restores every monitor, so no restore retry or
        # reconcile outlives the connection; open DataPipes also end with it
        self._end_monitor_session()
        self._clear_sse_pipe_callbacks()
        told, self._caller_connected = self._caller_connected, False
        if told and self._caller_on_disconnected is not None:
            try:
                await self._call_user(self._caller_on_disconnected, reason, has_error)
            except Exception as e:
                self.debug_message(f'Error {e} in user disconnected event handler')

        await super().on_disconnected(reason, has_error)

    async def on_connect_error(self, error: Exception) -> None:
        """
        Handle connection attempt failure.

        Called when a connection or reconnect attempt fails (e.g. in persist mode).
        If you provided an on_connect_error callback when creating the client,
        it will be called with the error message.

        Args:
            error: The exception from the failed connection attempt.

        Example:
            async def my_connect_error_handler(message):
                print(f"Connection failed: {message}")

            client = RocketRideClient(uri, auth, persist=True, on_connect_error=my_connect_error_handler)
        """
        if self._caller_on_connect_error is not None:
            try:
                await self._call_user(self._caller_on_connect_error, str(error))
            except Exception as e:
                self.debug_message(f'Error {e} in user on_connect_error handler')

        await super().on_connect_error(error)

    def _account_pushed(self, account: Dict[str, Any]) -> None:
        """
        Keep a pushed account as the signed-in one.

        What the server does (``serverFeatures``) is said once, at login: an
        update keeps it. The pushed ``userToken`` is blank by design, and a
        blank one never replaces the signed-in ``userToken`` or the key a
        reconnect signs in with. While signed out there is no account to
        update, and the push makes none. One that arrives while a login waits
        for its answer is kept for that login.

        Args:
            account: The ``apaext_account`` body, a whole ConnectResult.
        """
        # A login waiting for its answer applies the newest push once it has
        # stored the answer (``_internal_login``): applied now, the answer
        # would replace it, or with no account yet it would be dropped
        if getattr(self, '_login_pending', False):
            self._login_push = account
            return
        signed_in = getattr(self, '_connect_result', None)
        if signed_in is None:
            return
        updated = dict(account)
        if 'serverFeatures' in signed_in:
            updated['serverFeatures'] = signed_in['serverFeatures']
        if not updated.get('userToken') and 'userToken' in signed_in:
            updated['userToken'] = signed_in['userToken']
        self._connect_result = updated
        # The key comes from the push itself, never from the account a caller was given
        if account.get('userToken'):
            self._apikey = account['userToken']

    async def on_event(self, message: Dict[str, Any]) -> None:
        """
        Handle incoming events from the RocketRide server.

        Called automatically when events are received from the server. Events
        include progress updates, status changes, completion notifications, and
        other real-time information about your operations.

        Args:
            message: Complete event message with type, body, and metadata

        Event Structure:
            {
                "event": "apaevt_status_upload",  # Event type
                "body": {                         # Event-specific data
                    "action": "write",
                    "filepath": "/path/to/file.pdf",
                    "bytes_sent": 1048576,
                    "file_size": 5242880
                },
                "seq": 123,                       # Sequence number
                "type": "event"                   # Message type
            }

        Common Event Types:
            - apaevt_status_upload: File upload progress
            - apaevt_status_processing: Pipeline processing updates
            - apaevt_status_completion: Operation completion
            - apaevt_status_error: Error notifications

        Example Event Handler:
            async def handle_events(event):
                event_type = event['event']
                body = event['body']

                if event_type == 'apaevt_status_upload':
                    if body['action'] == 'write':
                        progress = (body['bytes_sent'] / body['file_size']) * 100
                        print(f"Upload {body['filepath']}: {progress:.1f}%")
                    elif body['action'] == 'complete':
                        print(f"Upload completed: {body['filepath']}")

            client = RocketRideClient(uri, auth, on_event=handle_events)
        """
        # Extract event information
        event_type = message.get('event', 'unknown')
        event_body = message.get('body', {})
        seq_num = message.get('seq', 0)

        # Forward to VS Code debugger if available
        self._send_vscode_event(event_type=event_type, body=event_body)

        # The server pushed the whole account again: what get_account_info() answers,
        # before the caller's own handler below reads it
        if event_type == 'apaext_account' and isinstance(event_body, dict):
            self._account_pushed(event_body)

        # Dispatch pipe-scoped SSE events to the registered DataPipe callback,
        # by the request tree (never by the slot, which the next pipe reuses)
        if event_type == 'apaevt_sse':
            trace_id = event_body.get('traceId')
            callback = self._sse_pipe_callbacks.get(trace_id) if isinstance(trace_id, str) else None
            # ... or to the callback of the one-frame request the server names by its number
            if callback is None:
                request_seq = event_body.get('requestSeq')
                if isinstance(request_seq, int) and not isinstance(request_seq, bool):
                    callback = self._sse_request_callbacks.get(request_seq)
            if callback is not None:
                try:
                    await self._call_user(callback, event_body.get('type', ''), event_body.get('data', {}))
                except Exception as e:
                    self.debug_message(f'Error in SSE callback for trace {trace_id}: {e}')

        # The SDK's own sessions hear the event first (a LogEventStream
        # delivers its stream's live events itself). A listener's failure
        # never reaches the connection or the other listeners.
        for listener in list(self._event_subscribers):
            try:
                listener(message)
            except Exception as e:
                self.debug_message(f'Error in an event subscriber for {event_type} (seq {seq_num}): {e}')

        # Call user-provided event handler if available
        if self._caller_on_event is not None:
            try:
                await self._call_user(self._caller_on_event, message)
            except Exception as e:
                # Log errors but don't let user code break the connection
                self.debug_message(f'Error in user event handler for {event_type} (seq {seq_num}): {e}')

    def subscribe_events(self, listener: Callable[[Dict[str, Any]], None]) -> Callable[[], None]:
        """
        Hear every server event this client receives, beside the caller's own ``on_event``.

        For the SDK's own sessions: a ``LogEventStream`` takes its stream's
        live events from here, so a host never has to route them in.

        Args:
            listener: Called synchronously with each event message, in arrival order.

        Returns:
            A function that removes the listener.
        """

        # Each registration is its own entry, so a disposer removes its own
        # registration and nothing else: called twice, or after the same
        # function was registered again, it leaves that one alone
        def entry(message: Dict[str, Any]) -> None:
            """This registration of the listener."""
            listener(message)

        self._event_subscribers.append(entry)

        def unsubscribe() -> None:
            """Remove this registration; a second call does nothing."""
            if entry in self._event_subscribers:
                self._event_subscribers.remove(entry)

        return unsubscribe

    def subscribe_connected(self, listener: Callable[[], None]) -> Callable[[], None]:
        """
        Hear every established connection of this client (the first, and each one after a drop), beside the caller's own ``on_connected``.

        For the SDK's own sessions: a ``LogEventStream`` reads the disk
        again for whatever was recorded while the connection was down. It
        is a public method only because the session is a separate class and
        has to call it; an application uses ``on_connected``.

        Args:
            listener: Called synchronously once the monitors are subscribed again.

        Returns:
            A function that removes the listener.
        """

        # Each registration is its own entry (see subscribe_events)
        def entry() -> None:
            """This registration of the listener."""
            listener()

        self._connect_subscribers.append(entry)

        def unsubscribe() -> None:
            """Remove this registration; a second call does nothing."""
            if entry in self._connect_subscribers:
                self._connect_subscribers.remove(entry)

        return unsubscribe

    def _register_sse_pipe(self, trace_id: str, callback: Callable, *, session: Optional[int] = None) -> None:
        """Register a pipe-scoped SSE callback under its request tree's traceId. Called by DataPipe after open()."""
        if session is not None and session != getattr(self, '_sse_pipe_session', 0):
            return
        self._sse_pipe_callbacks[trace_id] = callback

    def _unregister_sse_pipe(self, trace_id: str) -> None:
        """Remove a pipe-scoped SSE callback by its request tree's traceId. Called by DataPipe after close()."""
        self._sse_pipe_callbacks.pop(trace_id, None)

    def _clear_sse_pipe_callbacks(self) -> None:
        """Clear all open DataPipe SSE callbacks when the session or transport ends."""
        self._sse_pipe_session = getattr(self, '_sse_pipe_session', 0) + 1
        callbacks = getattr(self, '_sse_pipe_callbacks', None)
        if callbacks is not None:
            callbacks.clear()

    def _register_sse_request(self, request_seq: int, callback: Callable) -> None:
        """Register a request-scoped SSE callback under the request's own number, before the request is sent."""
        self._sse_request_callbacks[request_seq] = callback

    def _unregister_sse_request(self, request_seq: int) -> None:
        """Remove a request-scoped SSE callback, once the request is answered."""
        self._sse_request_callbacks.pop(request_seq, None)

    @staticmethod
    def _validate_monitor_types(types: Any, name: str = 'types') -> List[str]:
        """Validate that monitor/event types are a sequence of strings, never a bare string."""
        if isinstance(types, (str, bytes)) or not isinstance(types, (list, tuple, set, frozenset)):
            raise TypeError(f"{name} must be a sequence of event type names, not {type(types).__name__}; e.g. ['task']")
        type_list = list(types)
        if not all(isinstance(t, str) for t in type_list):
            raise TypeError(f'{name} must contain only string event type names')
        return type_list

    async def set_events(self, token: str, event_types: List[str], pipe_id: int = None) -> None:
        """
        Subscribe to specific types of events from the server.

        .. deprecated::
            Use :meth:`add_monitor` / :meth:`remove_monitor` instead.

        Tell the server which events you want to receive. This filters the
        event stream to only include events you're interested in, reducing
        network traffic and processing overhead.

        Args:
            token: The control id (a ``use()``/``submit()`` result's ``token``) whose events you want
            event_types: List of event type names to subscribe to

        Raises:
            TypeError: If ``event_types`` is a bare string or not a list/sequence of strings
            RuntimeError: If event subscription fails

        Available Event Types (EVENT_TYPE names, case-insensitive):
            - 'SUMMARY': Periodic consolidated status updates
            - 'DETAIL': Real-time detailed processing events
            - 'TASK': Pipeline lifecycle events (begin, end, restart, running)
            - 'FLOW': Pipeline execution flow and trace events
            - 'OUTPUT': Standard output and logging messages
            - 'SSE': Server-sent events from streaming nodes
            - 'DEBUGGER': Debug protocol events
            - 'BILLING': Billing events
            - 'DEPLOY': Deploy rail events
            - 'ALL': All standard event categories (excludes OPS)
            - 'NONE': Unsubscribe from all events

        Example:
            # Subscribe to status summaries and task lifecycle events
            await client.set_events(token, ['SUMMARY', 'TASK'])

            # Now upload files and receive progress events
            results = await client.send_files(files, token)

            # Subscribe to summaries, flow traces, and SSE
            await client.set_events(token, ['SUMMARY', 'FLOW', 'SSE'])
        """
        # Refuse a bare string or non-string types before anything is sent or recorded
        event_types = self._validate_monitor_types(event_types, 'event_types')
        if pipe_id is not None:
            await self.call('rrext_monitor', token=token, types=event_types, pipeId=pipe_id)
            return

        warnings.warn(
            'set_events() is deprecated; use add_monitor() / remove_monitor() instead',
            DeprecationWarning,
            stacklevel=2,
        )
        key: Dict[str, Any] = {'token': token}
        key_str = self._monitor_key_to_string(key)
        types = list(dict.fromkeys(t.lower() if isinstance(t, str) else t for t in event_types))
        turn = self._set_events_locks.get(key_str)
        if turn is None:
            turn = self._set_events_locks[key_str] = _SetEventsTurn()
        turn.users += 1
        try:
            async with turn.lock:
                # The key's entry as this replacement found it, put back if the server refuses the replacement
                prev_keys = self._monitor_keys.get(key_str)
                prev_adds = self._monitor_adds.get(key_str)
                prev_landed = {c for held in (prev_adds or {}).values() for c in held} & self._monitor_adds_landed
                self._drop_monitor_adds(key_str)
                call: Optional[int] = None
                ours_keys: Optional[Dict[str, int]] = None
                ours_adds: Optional[Dict[str, List[int]]] = None
                if types:
                    self._monitor_add_id += 1
                    call = self._monitor_add_id
                    ours_keys = self._monitor_keys[key_str] = {t: 1 for t in types}
                    ours_adds = self._monitor_adds[key_str] = {t: [call] for t in types}
                else:
                    self._monitor_keys.pop(key_str, None)
                session = self._monitor_session
                journal = turn.journal = _SetEventsJournal()
                try:
                    landed = await self._send_monitor(key_str, key, types)
                    if call is not None:
                        self._mark_monitor_add_landed(key_str, call)
                    if landed or not types:
                        self._cancel_monitor_retry(key_str)
                except Exception:
                    if self._set_events_entry_untouched(key_str, types, call, ours_keys, ours_adds):
                        # Nothing changed the key since: the subscription accepted before this one stands again
                        self._restore_set_events_entry(key_str, prev_keys, prev_adds, prev_landed)
                    elif journal.cleared:
                        # A clear dropped the found subscription: only this call's references go
                        if call is not None:
                            self._take_back_monitor_add(key_str, types, call)
                    else:
                        # An add or a remove changed the key since: the found subscription stands again with them
                        self._replay_set_events_refusal(
                            key_str, types, call, prev_keys, prev_adds, prev_landed, journal
                        )
                    raise
                finally:
                    turn.journal = None
                    self._monitor_drained(key_str, key, session)
        finally:
            # The key's lock goes once no replacement for it is running or waiting
            turn.users -= 1
            if not turn.users and self._set_events_locks.get(key_str) is turn:
                del self._set_events_locks[key_str]

    def _set_events_entry_untouched(
        self,
        key_str: str,
        types: List[str],
        call: Optional[int],
        ours_keys: Optional[Dict[str, int]],
        ours_adds: Optional[Dict[str, List[int]]],
    ) -> bool:
        """
        Whether nothing changed a key since a set_events replacement wrote its entry.

        Every add_monitor, remove_monitor and clear of a key sends a request
        for it, so one made while the replacement's own was in flight marks
        the key overlapped (``_monitor_overlapped``); the key keeps that mark
        until the replacement's answer drains it. A clear also removes the
        entry, and an add or remove changes it in place.
        """
        if key_str in self._monitor_overlapped:
            return False
        if ours_keys is None:
            return key_str not in self._monitor_keys and key_str not in self._monitor_adds
        return (
            self._monitor_keys.get(key_str) is ours_keys
            and self._monitor_adds.get(key_str) is ours_adds
            and ours_keys == {t: 1 for t in types}
            and ours_adds == {t: [call] for t in types}
        )

    def _restore_set_events_entry(
        self,
        key_str: str,
        prev_keys: Optional[Dict[str, int]],
        prev_adds: Optional[Dict[str, List[int]]],
        prev_landed: set,
    ) -> None:
        """Put back the entry a refused set_events replacement found, with the landed marks of its adds."""
        self._drop_monitor_adds(key_str)
        if prev_keys:
            self._monitor_keys[key_str] = prev_keys
            if prev_adds:
                self._monitor_adds[key_str] = prev_adds
                self._monitor_adds_landed |= prev_landed
        else:
            self._monitor_keys.pop(key_str, None)

    def _set_events_journal(self, key_str: str) -> Optional[_SetEventsJournal]:
        """The journal of the set_events replacement of a key in flight, if one is."""
        turn = self._set_events_locks.get(key_str)
        return turn.journal if turn is not None else None

    def _replay_set_events_refusal(
        self,
        key_str: str,
        types: List[str],
        call: Optional[int],
        prev_keys: Optional[Dict[str, int]],
        prev_adds: Optional[Dict[str, List[int]]],
        prev_landed: set,
        journal: _SetEventsJournal,
    ) -> None:
        """
        Put back the subscription a refused set_events replacement found, with the adds and removes made since.

        The replacement's own references go. Each remove made while it was in
        flight is replayed as if the found subscription had stood: a remove
        gives up the oldest landed reference, so where the found subscription
        held a landed one of that type, the remove takes it, and the
        reference the remove gave up comes back (unless its add was refused).
        A remove that gave up the replacement's own reference, or a refused
        add's, takes the found subscription's oldest one of that type instead.

        An add that was in flight when the replacement began settled since:
        a refused one's references are not put back (its caller was told it
        failed), and an accepted one's come back marked landed.
        """
        if call is not None:
            self._take_back_monitor_add(key_str, types, call)
        found_keys = dict(prev_keys or {})
        found_adds: Dict[str, List[int]] = {}
        for t, held in (prev_adds or {}).items():
            kept = [c for c in held if c not in journal.refused]
            dropped = len(held) - len(kept)
            if dropped and t in found_keys:
                found_keys[t] -= dropped
                if found_keys[t] <= 0:
                    del found_keys[t]
            if kept:
                found_adds[t] = kept
        landed_now = prev_landed | journal.landed
        put_back: List[tuple] = []
        for t, given, given_landed in journal.removals:
            if given is not None and (given == call or given in journal.refused):
                given = None
            if found_keys.get(t, 0) <= 0:
                continue
            held = found_adds.get(t) or []
            at = next((i for i, c in enumerate(held) if c in landed_now), None)
            if at is None and not held:
                at = -1  # A count with no owner list: an older reference, taken as landed
            if at is None and given is not None:
                continue  # The found subscription has only unanswered ones, and the remove's choice stands
            if at is not None and at >= 0:
                held.pop(at)
            elif held:
                held.pop(0)
            found_keys[t] -= 1
            if not found_keys[t]:
                del found_keys[t]
            if given is not None:
                put_back.append((t, given, given_landed or given in journal.landed))

        found_keys = {t: n for t, n in found_keys.items() if n > 0}
        if not found_keys and not put_back:
            return
        ref_counts = self._monitor_keys.setdefault(key_str, {})
        owners = self._monitor_adds.setdefault(key_str, {})
        for t, given, given_landed in put_back:
            ref_counts[t] = ref_counts.get(t, 0) + 1
            owners[t] = sorted(owners.get(t, []) + [given])
            if given_landed:
                self._monitor_adds_landed.add(given)
        for t, n in found_keys.items():
            ref_counts[t] = ref_counts.get(t, 0) + n
            held = found_adds.get(t)
            if held:
                owners[t] = sorted(owners.get(t, []) + held)
                self._monitor_adds_landed.update(c for c in held if c in landed_now)
        if not owners:
            self._monitor_adds.pop(key_str, None)

    # =========================================================================
    # MONITOR SUBSCRIPTION MANAGEMENT
    # =========================================================================

    async def add_monitor(self, key: Dict[str, Any], types: List[str]) -> None:
        """
        Add a monitor subscription. If the key already exists, the new types
        are merged via reference counting and the merged set is sent to the server.

        A ``"team_id"`` in the key addresses the team's DEPLOYED run.
        Without it the server binds the subscription to the caller's OWN
        run — the run of a pipeline they sent by default (run kind
        ``"dev"``), or the caller's PERSONAL (@me) deploy
        run when ``"run_kind": "deploy"`` is set (deploy-kind but
        user-owned, the one case team-presence cannot express).

        Args:
            key: Monitor key — ``{"token": "..."}`` (the control id; a
                 restart keeps it, so the subscription stays) for one
                 control, or ``{"project_id": "...", "source": "..."}`` (optionally
                 with ``"pipe_id"``, ``"team_id"``, ``"run_kind"`` and/or
                 ``"version"``, the pinned version of a pinned run, which
                 publishes under its own key).
            types: Event types to subscribe to (e.g. ``['summary', 'flow']``).

        Raises:
            TypeError: If ``types`` is a bare string or not a list/sequence of strings.
        """
        validated = self._validate_monitor_types(types, 'types')
        key_str = self._monitor_key_to_string(key)
        if not types:
            return
        ref_counts = self._monitor_keys.get(key_str)
        if ref_counts is None:
            ref_counts = {}
            self._monitor_keys[key_str] = ref_counts

        # Increment reference counts, each one this call's own (F77)
        self._monitor_add_id += 1
        call = self._monitor_add_id
        owners = self._monitor_adds.setdefault(key_str, {})
        normalized = [t.lower() for t in validated]
        for t in normalized:
            ref_counts[t] = ref_counts.get(t, 0) + 1
            owners.setdefault(t, []).append(call)

        # Send merged types to server at once; on failure, take back only this
        # call's references. The types are this call's, taken now: a later
        # call's change is its own request's
        session = self._monitor_session
        try:
            landed = await self._send_monitor(key_str, key, list(ref_counts.keys()))
            self._mark_monitor_add_landed(key_str, call)
            journal = self._set_events_journal(key_str)
            if journal is not None:
                journal.landed.add(call)
            # Landed in this session: the server holds this key's subscription
            # now, so a pending restore retry has nothing left to do
            if landed:
                self._cancel_monitor_retry(key_str)
            self._monitor_drained(key_str, key, session)
        except Exception:
            # Refused: the registry gives back only this call's references, and
            # once the key's requests drain the server is brought to the
            # registry's set if it holds another (a request that carried these
            # types may land)
            self._take_back_monitor_add(key_str, normalized, call)
            journal = self._set_events_journal(key_str)
            if journal is not None:
                journal.refused.add(call)
            self._monitor_drained(key_str, key, session)
            raise

    def _mark_monitor_add_landed(self, key_str: str, call: int) -> None:
        """
        Record that an add_monitor call's request was answered with success (F77).

        Only while the key still holds one of its references: a
        remove_monitor then gives up such a reference before one still
        unanswered.
        """
        owners = self._monitor_adds.get(key_str, {})
        if any(call in held for held in owners.values()):
            self._monitor_adds_landed.add(call)

    def _forget_monitor_add_if_unheld(self, owners: Dict[str, List[int]], call: int) -> None:
        """Forget that an add call landed once the key holds none of its references (F77)."""
        if not any(call in held for held in owners.values()):
            self._monitor_adds_landed.discard(call)

    def _drop_monitor_adds(self, key_str: str) -> None:
        """Drop a key's owner lists, and the landed marks of the calls in them (F77)."""
        owners = self._monitor_adds.pop(key_str, None) or {}
        for held in owners.values():
            for call in held:
                self._monitor_adds_landed.discard(call)

    async def remove_monitor(self, key: Dict[str, Any], types: List[str]) -> None:
        """
        Remove a monitor subscription. Decrements reference counts for the
        given types. Only unsubscribes a type from the server when its count
        reaches 0.

        Args:
            key: Monitor key (must match the key used in add_monitor).
            types: Event types to unsubscribe from.

        Raises:
            TypeError: If ``types`` is a bare string or not a list/sequence of strings.
        """
        validated = self._validate_monitor_types(types, 'types')
        key_str = self._monitor_key_to_string(key)
        if not types:
            return
        ref_counts = self._monitor_keys.get(key_str)
        # A set_events replacement of the key in flight replays this remove if it is refused
        journal = self._set_events_journal(key_str)
        if ref_counts is None:
            if journal is not None:
                journal.removals.extend((t.lower(), None, False) for t in validated)
            return

        # Decrement reference counts; each gives up the oldest reference whose
        # add landed, or the oldest when none has (F77, N2)
        owners = self._monitor_adds.get(key_str, {})
        for raw_t in validated:
            t = raw_t.lower()
            current = ref_counts.get(t, 0)
            if current <= 1:
                ref_counts.pop(t, None)
            else:
                ref_counts[t] = current - 1
            held = owners.get(t)
            given: Optional[int] = None
            given_landed = False
            if held:
                at = next((i for i, call in enumerate(held) if call in self._monitor_adds_landed), 0)
                given = held.pop(at)
                given_landed = given in self._monitor_adds_landed
                self._forget_monitor_add_if_unheld(owners, given)
                if not held:
                    owners.pop(t, None)
            if journal is not None:
                journal.removals.append((t, given, given_landed))

        session = self._monitor_session
        try:
            # Send merged types (or unsubscribe if empty) at once, as this call leaves them
            landed = await self._send_monitor(key_str, key, list(ref_counts.keys()))
            # The sync landed in this session, or nothing is left to restore: a
            # pending restore retry has nothing left to do
            if landed or not ref_counts:
                self._cancel_monitor_retry(key_str)
        finally:
            # Clean up empty keys, refused or not (N3): the dict this call
            # changed, not one a clear and a later add put in its place. A
            # refused remove keeps its local change; once the key's requests
            # drain, the server is brought to it
            if not ref_counts and self._monitor_keys.get(key_str) is ref_counts:
                self._monitor_keys.pop(key_str, None)
                self._drop_monitor_adds(key_str)
            self._monitor_drained(key_str, key, session)

    def _take_back_monitor_add(self, key_str: str, types: List[str], call: int) -> bool:
        """
        Take back a refused add_monitor call's references (F77).

        For each type, only if the key still holds that call's reference: a
        remove_monitor since may have given it up, and then a later add's
        reference stays. A key left with no type is dropped.

        Args:
            key_str: The key's registry string.
            types: The types the call added.
            call: The call's id.

        Returns:
            True when it took back a reference.
        """
        ref_counts = self._monitor_keys.get(key_str)
        owners = self._monitor_adds.get(key_str)
        if ref_counts is None or owners is None:
            return False
        took_back = False
        for raw_t in types:
            t = raw_t.lower() if isinstance(raw_t, str) else raw_t
            held = owners.get(t)
            if not held or call not in held:
                continue
            took_back = True
            held.remove(call)
            if not held:
                owners.pop(t, None)
            current = ref_counts.get(t, 0)
            if current <= 1:
                ref_counts.pop(t, None)
            else:
                ref_counts[t] = current - 1
        self._monitor_adds_landed.discard(call)
        if not ref_counts:
            self._monitor_keys.pop(key_str, None)
            self._drop_monitor_adds(key_str)
        return took_back

    async def clear_all_monitors(self) -> None:
        """Remove all monitor subscriptions from this client.

        Empties the local ref-count map, then sends an empty types list for
        each key it held to unsubscribe on the server.

        The map is emptied before the first request. A key added while
        the clear is under way is not cleared by it, whether or not the clear
        held it before: when the loop reaches a key that is back in the
        registry, the add (or a remove after it) sent its own request with the
        key's set, so the clear skips it, and that request's answer drains the
        key. A key re-added and removed again before the loop reaches it is
        gone, and gets ``[]``.
        """
        self._cancel_monitor_retries()
        # A set_events replacement in flight no longer puts back what it found
        for turn in self._set_events_locks.values():
            if turn.journal is not None:
                turn.journal.cleared = True
        keys = list(self._monitor_keys.keys())
        self._monitor_keys.clear()
        self._monitor_adds.clear()
        self._monitor_adds_landed.clear()
        # The clear stops once its session ends (logout, a new login, a detach,
        # a lost transport): a monitor request after a deauth would have the
        # server close the socket, and a deauth already drops every monitor on
        # the server
        session = self._monitor_session
        for key_str in keys:
            if session != self._monitor_session:
                break
            if key_str in self._monitor_keys:
                continue
            key = self._monitor_string_to_key(key_str)
            if key is not None:
                try:
                    await self._send_monitor(key_str, key, [])
                except Exception:
                    pass  # Best-effort — server may have already cleared; the drain below follows a refusal up
                self._monitor_drained(key_str, key, session)

    async def identify(self, client_name: str) -> None:
        """Update this connection's display name on the server.

        Useful when an app plugin loads and wants the server monitor to show
        a more descriptive name instead of the generic client name sent at
        auth time.

        Args:
            client_name: The new display name for this connection.
        """
        await self.call('rrext_identify', clientName=client_name)

    async def _send_monitor(self, key_str: str, key: Dict[str, Any], types: List[str], reserved: bool = False) -> bool:
        """
        Send one monitor request for a key, of any kind, counted in flight until it is answered.

        An explicit call's, a restore, a retry or a resync all send through
        here (``_monitor_in_flight``). Answered with success in the session
        it was sent in, its set becomes the key's last answered set
        (``_monitor_acked``). The caller makes its own registry change for
        the answer, then calls ``_monitor_drained``.

        Args:
            key_str: The key's registry string.
            key: The key.
            types: The types to send, as the caller took them.
            reserved: The request was counted in flight already, when it was scheduled (a resync).

        Returns:
            True when it was sent and answered with success in the session it
            was sent in; its refusal is raised.
        """
        session = self._monitor_session
        if not self._monitor_requests_go():
            if reserved:
                self._monitor_answered(key_str, session)
            return False
        if not reserved:
            self._monitor_in_flight[key_str] = self._monitor_in_flight.get(key_str, 0) + 1
            if self._monitor_in_flight[key_str] > 1:
                self._monitor_overlapped.add(key_str)
        try:
            await self._sync_monitor(key, types)
        finally:
            self._monitor_answered(key_str, session)
        if session != self._monitor_session:
            return False
        if types:
            self._monitor_acked[key_str] = list(types)
        else:
            self._monitor_acked.pop(key_str, None)
        return True

    def _monitor_answered(self, key_str: str, session: int) -> None:
        """Count one request for the key as answered (or never sent), in the session it was counted in."""
        if session != self._monitor_session:
            return
        left = self._monitor_in_flight.get(key_str, 0) - 1
        if left > 0:
            self._monitor_in_flight[key_str] = left
        else:
            self._monitor_in_flight.pop(key_str, None)

    def _monitor_drained(
        self, key_str: str, key: Dict[str, Any], session: int, refused: Optional[List[str]] = None
    ) -> None:
        """
        Keep the server in step with the registry: the one rule.

        Once the last request in flight for a key is answered, with success or
        refused (an explicit call's, a restore, a retry or a resync alike), and
        the set the server last answered for the key (``_monitor_acked``) is
        not the registry's set, the registry's set goes once more
        (``_resync_monitor``). That send is a request for the key too, so its
        own answer drains the key and is checked the same way.

        When two or more requests for the key were in flight together since it
        was last drained, the registry's set goes once even if the last
        answered set matches it: the server may answer overlapping requests in
        another order than it commits them (``_monitor_overlapped``). The resync
        alone overlaps nothing, so its own answer gets the plain check, and the
        rule ends.

        Otherwise nothing goes out while the session has moved on or no login
        is accepted (the next login replays the registry), while another
        request for the key is unanswered (its answer drains the key), or when
        the answer being handled is the server refusing this very set to a
        restore, a retry or a resync: asking again at once cannot help, and a
        retry, if one is due, asks later. A request the server never answers
        holds its key's drain until the session ends; a request timeout bounds
        that wait.

        Args:
            key_str: The key's registry string.
            key: The key.
            session: The monitor session the answered request was sent in.
            refused: The set a refused restore, retry or resync carried, when that refusal is the answer handled.
        """
        if session != self._monitor_session or not self._monitor_requests_go():
            return
        if self._monitor_in_flight.get(key_str, 0) > 0:
            return
        want = set(self._monitor_keys.get(key_str) or {})
        # Requests that overlapped may have been answered in another order than
        # the server committed them, so the last answer need not be what the
        # server holds: the registry's set goes once, whatever it says
        if key_str in self._monitor_overlapped:
            self._monitor_overlapped.discard(key_str)
        else:
            if want == set(self._monitor_acked.get(key_str, [])):
                return
            if refused is not None and want == set(refused):
                return
        # The target is the one the registry entry names, not the caller's key
        # dict, which it may have changed since
        self._resync_monitor(key_str, self._monitor_string_to_key(key_str) or key)

    def _resync_monitor(self, key_str: str, key: Dict[str, Any]) -> None:
        """
        Send the registry's set for a key whose requests drained while the server held another, in the background.

        The request is counted in flight at once, so nothing else can drain
        the key before it goes. The task's first step runs a loop tick later,
        and a logout, a clear or another call may run first. So the send
        checks then: nothing when the monitor session moved (a monitor request
        after a deauth would have the server close the socket), and otherwise
        the set the registry holds at that moment, or [] when the key is gone.
        Its answer drains the key again. A refusal is reported once; the same
        set is not asked for again (a later change of the key's set is).

        Args:
            key_str: The key's registry string.
            key: The key.
        """
        session = self._monitor_session
        self._monitor_in_flight[key_str] = self._monitor_in_flight.get(key_str, 0) + 1

        async def send() -> None:
            if session != self._monitor_session:
                return
            current = self._monitor_keys.get(key_str)
            types = list(current.keys()) if current else []
            try:
                await self._send_monitor(key_str, key, types, reserved=True)
            except Exception as e:
                if session != self._monitor_session:
                    return
                self._report_monitor_restore(f'Monitor {key_str} was not reconciled: {e}; it is not asked for again')
                self._monitor_drained(key_str, key, session, types)
                return
            # Landed alone with the set the registry still holds: the server holds
            # it, so a restore retry pending for the key has nothing left to do.
            # Not when the registry moved on meanwhile, or another request
            # overlapped it (the server may hold another set, and the drain below
            # follows up; the retry stays as the fallback)
            if (
                session == self._monitor_session
                and not self._monitor_in_flight.get(key_str)
                and key_str not in self._monitor_overlapped
                and set(types) == set(self._monitor_keys.get(key_str) or {})
            ):
                self._cancel_monitor_retry(key_str)
            self._monitor_drained(key_str, key, session)

        task = asyncio.get_running_loop().create_task(send())
        self._monitor_resyncs.add(task)
        task.add_done_callback(self._monitor_resyncs.discard)

    def _monitor_refusal_moot(self, key_str: str) -> bool:
        """
        Say whether a refused restore or retry for a key is moot, because a newer update for the key owns it.

        A clear or remove dropped the key from the registry meanwhile, or
        another request landed the registry's set (the key's last answered
        set is the registry's).
        """
        current = self._monitor_keys.get(key_str)
        return not current or set(current) == set(self._monitor_acked.get(key_str, []))

    def _report_monitor_owned(self, key_str: str, error: Exception) -> None:
        """Report a refused restore or retry that a newer update for the key owns: it is not asked for again."""
        self._report_monitor_restore(
            f'Monitor {key_str} was not restored: {error}; a newer update for it went out meanwhile and owns it, so it is not asked for again'
        )

    def _end_monitor_session(self) -> None:
        """
        End the monitor session.

        Its restore retries end, and what it counted in flight and last
        answered starts again (a deauth drops every monitor on the server, and
        the next login replays the registry). A request of the ended session
        that is answered later neither counts nor drains its key. For logout,
        the start of a login, a detach and a lost transport; not for
        clear_all_monitors.
        """
        self._monitor_session += 1
        self._monitor_session_live = False
        # A resync of the ended session sends nothing (it checks the session first)
        self._monitor_resyncs.clear()
        self._monitor_in_flight.clear()
        self._monitor_overlapped.clear()
        self._monitor_acked.clear()
        self._cancel_monitor_retries()

    def _monitor_requests_go(self) -> bool:
        """Whether a monitor request may go out now: connected, and the server accepted this session's login."""
        return self.is_connected() and getattr(self, '_monitor_session_live', True)

    async def _sync_monitor(self, key: Dict[str, Any], merged_types: List[str]) -> None:
        """Send a type list for a monitor key to the server, as the caller took it."""
        # Nothing goes out unless connected and the server accepted this session's login
        if not self._monitor_requests_go():
            return

        if 'token' in key:
            await self.call('rrext_monitor', token=key['token'], types=merged_types)
        else:
            args: Dict[str, Any] = {
                'projectId': key['project_id'],
                'source': key['source'],
                'types': merged_types,
            }
            if 'pipe_id' in key and key['pipe_id'] is not None:
                args['pipeId'] = key['pipe_id']
            # teamId addresses the team's deploy run. Absent, runKind selects
            # the caller's own continuum: dev (default) or the personal @me
            # deploy run.
            if key.get('team_id'):
                args['teamId'] = key['team_id']
            elif key.get('run_kind') == 'deploy':
                args['runKind'] = key['run_kind']
            # A pinned run publishes under its own key
            if key.get('version') is not None:
                args['version'] = key['version']
            await self.call('rrext_monitor', **args)

    async def _resubscribe_all_monitors(self) -> None:
        """
        Replay all active monitor subscriptions to the server.
        Called automatically after reconnection.

        A restore the server refuses is reported on the debug channel as a
        failure and asked for again in the background, so the key
        does not stay without live events until the next connection: at most
        ``_MONITOR_RESTORE_RETRY_ATTEMPTS`` times, and not at all when the
        refusal says asking again cannot help (``_MONITOR_RESTORE_FINAL_CODES``).
        This restore replaces every retry an earlier connection left, and
        stops before its next key once it is superseded (clear_all_monitors,
        logout, detach, a disconnect or a newer restore), so it never
        subscribes a key again after the registry was cleared. Each answer
        drains its key (``_monitor_drained``); a refusal is moot when another
        request for the key landed the registry's set meanwhile
        (``_monitor_refusal_moot``).
        """
        self._cancel_monitor_retries()
        generation = self._monitor_restore_generation
        for key_str in list(self._monitor_keys.keys()):
            if generation != self._monitor_restore_generation:
                return
            key = self._monitor_string_to_key(key_str)
            current = self._monitor_keys.get(key_str)
            if key is None or not current:
                continue
            session = self._monitor_session
            types = list(current.keys())
            try:
                await self._send_monitor(key_str, key, types)
            except Exception as e:
                if session != self._monitor_session:
                    continue
                if self._monitor_refusal_moot(key_str):
                    self._report_monitor_owned(key_str, e)
                elif generation != self._monitor_restore_generation:
                    # A newer restore or a disconnect since this one began owns the key now
                    self._monitor_drained(key_str, key, session, types)
                    return
                elif self._monitor_restore_refused(key_str, e, 0):
                    self._schedule_monitor_retry(key_str, generation)
                self._monitor_drained(key_str, key, session, types)
                continue
            self._monitor_drained(key_str, key, session)

    def _monitor_restore_refused(self, key_str: str, error: Exception, attempt: int) -> bool:
        """
        Report a refused monitor restore and say whether to ask again.

        Not when the refusal's code says asking again cannot help
        (``_MONITOR_RESTORE_FINAL_CODES``), and not after the last of
        ``_MONITOR_RESTORE_RETRY_ATTEMPTS`` retries; either is reported once,
        as giving up until the next login.

        Args:
            key_str: The key's registry string.
            error: The refusal.
            attempt: Which retry was refused: 0 for the restore itself.

        Returns:
            True when the key is to be asked for again.
        """
        code = getattr(error, 'code', None)
        if (
            isinstance(code, str)
            and code in _MONITOR_RESTORE_FINAL_CODES
            and (code != 'TASK_PERMISSION_DENIED' or key_str.startswith(_MONITOR_CONTROL_KEY_PREFIX))
        ):
            self._report_monitor_restore(
                f'Monitor {key_str} was not restored: {error}; asking again cannot help ({code}), so it waits for the next login'
            )
            return False
        if attempt >= _MONITOR_RESTORE_RETRY_ATTEMPTS:
            self._report_monitor_restore(
                f'Monitor {key_str} was not restored after {attempt} attempts: {error}; giving up until the next login'
            )
            return False
        self._report_monitor_restore(
            f'Monitor {key_str} was not restored: {error}; asking again in {self._monitor_retry_delay(attempt + 1):g} s'
        )
        return True

    @staticmethod
    def _monitor_retry_delay(attempt: int) -> float:
        """
        The wait before a retry of a refused monitor restore: 1 s, doubling, at most ``_MONITOR_RESTORE_RETRY_MAX``.

        Args:
            attempt: Which retry (1 for the first).

        Returns:
            The wait, in seconds.
        """
        return min(_MONITOR_RESTORE_RETRY_FIRST * 2 ** (attempt - 1), _MONITOR_RESTORE_RETRY_MAX)

    def _report_monitor_restore(self, message: str) -> None:
        """
        Say one line about a monitor restore on the debug channel.

        A caller's debug callback that raises must not end a retry,
        so its failure is caught here and goes no further.

        Args:
            message: The line.
        """
        try:
            self.debug_message(message)
        except Exception:
            # The caller's own debug callback failed; the restore goes on without its report
            pass

    def _schedule_monitor_retry(self, key_str: str, generation: int) -> None:
        """
        Start asking for a refused monitor restore again.

        Replaces any retry the key already has, so one key never has two. A
        retry from an older restore generation neither replaces nor cancels
        anything: a newer restore, or a disconnect, owns the key now.

        Args:
            key_str: The key's registry string.
            generation: The restore generation the retry belongs to.
        """
        if generation != self._monitor_restore_generation:
            return
        self._cancel_monitor_retry(key_str)
        retry = _MonitorRetry(generation)
        self._monitor_retries[key_str] = retry
        retry.task = asyncio.get_running_loop().create_task(self._retry_monitor_restore(key_str, retry))

    async def _monitor_retry_wait(self, delay: float, stop: asyncio.Event) -> bool:
        """
        Wait before the next ask for a refused restore.

        Args:
            delay: The wait, in seconds.
            stop: Set when the retry is cancelled.

        Returns:
            True when the retry was cancelled during the wait.
        """
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
            return True
        except asyncio.TimeoutError:
            return stop.is_set()

    async def _retry_monitor_restore(self, key_str: str, retry: _MonitorRetry) -> None:
        """
        Ask for a refused monitor restore again until it lands.

        Each refusal doubles the wait, up to ``_MONITOR_RESTORE_RETRY_MAX``,
        and is reported (``_monitor_restore_refused``), which also ends the
        retry after the last attempt or on a refusal asking again cannot
        change. It stops, too, when its entry was cancelled or replaced, when
        a newer restore or a disconnect moved the generation on, when the key
        was dropped, or when the connection is gone. Each answer drains the key
        (``_monitor_drained``); a refusal is moot when another request for the
        key landed the registry's set meanwhile (``_monitor_refusal_moot``).

        Args:
            key_str: The key's registry string.
            retry: The retry's entry, as ``_monitor_retries`` held it when it was scheduled.
        """

        def live() -> bool:
            return (
                self._monitor_retries.get(key_str) is retry
                and retry.generation == self._monitor_restore_generation
                and not retry.stop.is_set()
            )

        attempt = 1
        try:
            while True:
                if await self._monitor_retry_wait(self._monitor_retry_delay(attempt), retry.stop) or not live():
                    return
                key = self._monitor_string_to_key(key_str)
                current = self._monitor_keys.get(key_str)
                authenticated = getattr(self, '_authenticated', True)
                if key is None or not current or not self.is_connected() or not authenticated:
                    return
                session = self._monitor_session
                types = list(current.keys())
                try:
                    await self._send_monitor(key_str, key, types)
                except Exception as e:
                    if session != self._monitor_session:
                        return
                    if self._monitor_refusal_moot(key_str):
                        self._report_monitor_owned(key_str, e)
                        self._monitor_drained(key_str, key, session, types)
                        return
                    again = live() and self._monitor_restore_refused(key_str, e, attempt)
                    self._monitor_drained(key_str, key, session, types)
                    if not again:
                        return
                    attempt += 1
                    continue
                if live():
                    self._report_monitor_restore(f'Monitor {key_str} restored on a retry')
                self._monitor_drained(key_str, key, session)
                return
        finally:
            if self._monitor_retries.get(key_str) is retry:
                self._monitor_retries.pop(key_str, None)

    def _cancel_monitor_retry(self, key_str: str) -> None:
        """
        End one key's restore retry, if it has one.

        Args:
            key_str: The key's registry string.
        """
        retry = self._monitor_retries.pop(key_str, None)
        if retry is not None:
            retry.stop.set()

    def _cancel_monitor_retries(self) -> None:
        """End every restore retry and move the generation on, so a retry already asking stops when its answer comes."""
        self._monitor_restore_generation += 1
        for key_str in list(self._monitor_retries.keys()):
            self._cancel_monitor_retry(key_str)

    @staticmethod
    def _monitor_key_to_string(key: Dict[str, Any]) -> str:
        """Convert a monitor key dict to a stable string for map lookup.

        Project keys use a JSON-array encoding because the ids are free
        text: a delimiter-joined string cannot round-trip a source that
        contains the delimiter (a source like 'chat@legacy' would decode
        as a team scope) — and reconnect round-trips EVERY key through
        this pair, so a misparse silently rewrites the subscription. MUST
        stay symmetric with :meth:`_monitor_string_to_key`. The string is
        private registry state; it never travels on the wire.
        """
        if 'token' in key:
            unknown = [k for k in key if k not in _MONITOR_TOKEN_KEYS]
            if unknown:
                raise ValueError(f'Unknown monitor key {unknown[0]!r} on token subscription')
            return f't:{key["token"]}'
        unknown = [k for k in key if k not in _MONITOR_PROJECT_KEYS]
        if unknown:
            first = unknown[0]
            expected = _MONITOR_KEY_HINTS.get(first)
            hint = f': use {expected!r}' if expected else ''
            raise ValueError(f'Unknown monitor key {first!r}{hint}')
        # Canonicalize run_kind to its WIRE semantics before it enters the
        # registry string, so keys that produce an identical server
        # subscription collapse to one entry (otherwise they ref-count
        # separately and the second _sync_monitor clobbers the first caller's
        # merged type set).
        # A team has two spellings on the wire, its bare id and its audience
        # `=team/<id>`, and the server keeps ONE subscription for both. Kept
        # apart here they would count separately, and the first holder to
        # let go would send an empty type list that removes the
        # subscription the other still counts on.
        team_id = key.get('team_id') or ''
        if team_id.startswith('=team/') and '/' not in team_id[6:]:
            team_id = team_id[6:]
        if team_id:
            # A team scope is ALWAYS the deploy continuum server-side (teamId
            # wins); run_kind is ignored there, so a team key WITH
            # run_kind='deploy' and one WITHOUT must collapse. Clear it.
            run_kind = ''
        else:
            # Teamless: 'dev' is the default continuum and _sync_monitor sends
            # runKind only for 'deploy', so a 'dev' key and a default (missing)
            # key produce an IDENTICAL subscription and MUST collapse. Only
            # 'deploy' stays distinct in slot 5. Anything else would key a dead
            # slot no run ever matches — reject rather than silently fork it.
            run_kind = key.get('run_kind') or ''
            if run_kind == 'dev':
                run_kind = ''
            if run_kind not in ('', 'deploy'):
                raise ValueError(f"invalid run_kind {run_kind!r} — expected 'dev' or 'deploy'")
        # run_kind and then version ride LAST so a registry string written
        # before either existed still parses (missing element -> '' -> dev,
        # and no pinned version).
        payload = [
            key['project_id'],
            key['source'],
            key.get('pipe_id'),
            team_id,
            run_kind,
            key.get('version'),
        ]
        return f'p:{json.dumps(payload)}'

    @staticmethod
    def _monitor_string_to_key(key_str: str) -> Optional[Dict[str, Any]]:
        """Reverse a key-string back to a monitor key dict."""
        if key_str.startswith('t:'):
            return {'token': key_str[2:]}
        if key_str.startswith('p:'):
            try:
                # run_kind, then version, were appended in later revisions —
                # tolerate the shorter legacy payloads (missing -> '' -> dev,
                # and no pinned version).
                parts = json.loads(key_str[2:])
                project_id, source, pipe_id, team_id = parts[:4]
                run_kind = parts[4] if len(parts) > 4 else ''
                version = parts[5] if len(parts) > 5 else None
            except (ValueError, TypeError, IndexError):
                # A malformed registry string has no valid key — skip it.
                return None
            key: Dict[str, Any] = {'project_id': project_id, 'source': source}
            if pipe_id is not None:
                key['pipe_id'] = pipe_id
            if team_id:
                key['team_id'] = team_id
            if run_kind == 'deploy':
                key['run_kind'] = run_kind
            if isinstance(version, int) and not isinstance(version, bool):
                key['version'] = version
            return key
        return None
