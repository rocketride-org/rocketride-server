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

    # Subscribe to specific event types
    await client.set_events(token, ['apaevt_status_upload', 'apaevt_status_processing'])
"""

import asyncio
import json
import sys
from typing import Awaitable, Callable, Dict, Any, Optional, List
from ..core import DAPClient
from ..types import EventCallback, ConnectCallback, ConnectErrorCallback, DisconnectCallback

# The first wait, in seconds, before a refused monitor restore is asked for
# again (R403); it doubles on each refusal
_MONITOR_RESTORE_RETRY_FIRST = 1.0

# The longest wait, in seconds, between two asks for a refused monitor restore (R403)
_MONITOR_RESTORE_RETRY_MAX = 30.0

# How many times a refused monitor restore is asked for again before the SDK
# gives up until the next login (R403): after 1, 2, 4, 8, 16 and 30 s
_MONITOR_RESTORE_RETRY_ATTEMPTS = 6

# The refusal codes that asking again cannot change (R403): the token names no
# registered control (TASK_NOT_REGISTERED), or the key itself is malformed
# (TASK_INVALID_ARGUMENT). A permission refusal carries no code, so it is told
# from a passing failure only by the attempt limit.
_MONITOR_RESTORE_FINAL_CODES = frozenset({'TASK_NOT_REGISTERED', 'TASK_INVALID_ARGUMENT'})


class _MonitorRetry:
    """One key's pending restore retry (R403): its stop signal and the task that asks."""

    def __init__(self, generation: int) -> None:
        """Make a retry for one restore generation; the task is attached once it starts."""
        self.generation = generation
        self.stop = asyncio.Event()
        self.task: Optional['asyncio.Task[None]'] = None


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
        # The SDK's own listeners for server events (DVR sessions), heard
        # before the caller's on_event (subscribe_events)
        self._event_subscribers: List[Callable[[Dict[str, Any]], None]] = []
        # The SDK's own listeners for an established connection (DVR
        # sessions), called before the caller's on_connected
        # (subscribe_connected)
        self._connect_subscribers: List[Callable[[], None]] = []
        # Reference-counted monitor subscriptions: key_string → {event_type: ref_count}
        self._monitor_keys: Dict[str, Dict[str, int]] = {}
        # The keys whose restore the server refused after a connect, each
        # waiting to be asked for again (R403): key_string → its retry. One
        # entry per key, so a key never has two retries; a retry whose entry
        # is gone or replaced stops.
        self._monitor_retries: Dict[str, _MonitorRetry] = {}
        # Moved on by every monitor restore and every disconnect; a retry
        # from an older one stops (R403)
        self._monitor_restore_generation = 0
        # Each monitor key's last queued rrext_monitor request (R403): every
        # request for a key, restore, retry or explicit, waits for the one
        # before it, because the server replaces the key's type set with each
        # request it finishes and finishes them in any order
        self._monitor_sync_tails: Dict[str, 'asyncio.Future[None]'] = {}

    def debug_message(self, msg: str) -> None:
        """Forward debug messages to the user callback (if set) after internal logging."""
        super().debug_message(msg)
        if self._caller_on_debug_message is not None:
            self._caller_on_debug_message(f'[{self._msg_type}]: {msg}')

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
                await self._caller_on_connected(connection_info)
            except Exception as e:
                self.debug_message(f'Error {e} in user connected event handler')
                raise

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
        # The next connect restores every monitor, so no restore retry
        # outlives the connection (R403)
        self._cancel_monitor_retries()
        told, self._caller_connected = self._caller_connected, False
        if told and self._caller_on_disconnected is not None:
            try:
                await self._caller_on_disconnected(reason, has_error)
            except Exception as e:
                self.debug_message(f'Error {e} in user disconnected event handler')
                raise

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
                await self._caller_on_connect_error(str(error))
            except Exception as e:
                self.debug_message(f'Error {e} in user on_connect_error handler')
                raise

        await super().on_connect_error(error)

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

        # Dispatch pipe-scoped SSE events to the registered DataPipe callback,
        # by the request tree (never by the slot, which the next pipe reuses)
        if event_type == 'apaevt_sse':
            trace_id = event_body.get('traceId')
            callback = self._sse_pipe_callbacks.get(trace_id) if isinstance(trace_id, str) else None
            if callback is not None:
                try:
                    await callback(event_body.get('type', ''), event_body.get('data', {}))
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
                await self._caller_on_event(message)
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

    def _register_sse_pipe(self, trace_id: str, callback: Callable) -> None:
        """Register a pipe-scoped SSE callback under its request tree's traceId. Called by DataPipe after open()."""
        self._sse_pipe_callbacks[trace_id] = callback

    def _unregister_sse_pipe(self, trace_id: str) -> None:
        """Remove a pipe-scoped SSE callback by its request tree's traceId. Called by DataPipe after close()."""
        self._sse_pipe_callbacks.pop(trace_id, None)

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
            RuntimeError: If event subscription fails

        Available Event Types:
            - 'apaevt_status_upload': File upload progress and completion
            - 'apaevt_status_processing': Pipeline processing updates
            - 'apaevt_status_completion': Operation completion events
            - 'apaevt_status_error': Error and warning notifications
            - 'apaevt_status_pipeline': Pipeline lifecycle events

        Example:
            # Subscribe to upload and processing events
            await client.set_events(token, [
                'apaevt_status_upload',
                'apaevt_status_processing'
            ])

            # Now upload files and receive progress events
            results = await client.send_files(files, token)

            # Subscribe to all status events
            await client.set_events(token, [
                'apaevt_status_upload',
                'apaevt_status_processing',
                'apaevt_status_completion',
                'apaevt_status_error'
            ])
        """
        # Build event subscription args
        args: Dict[str, Any] = {'types': event_types}
        if pipe_id is not None:
            args['pipeId'] = pipe_id

        await self.call('rrext_monitor', token=token, **args)

    # =========================================================================
    # MONITOR SUBSCRIPTION MANAGEMENT
    # =========================================================================

    async def add_monitor(self, key: Dict[str, Any], types: List[str]) -> None:
        """
        Add a monitor subscription. If the key already exists, the new types
        are merged via reference counting and the merged set is sent to the server.

        A ``"team_id"`` in the key addresses the team's DEPLOYED run.
        Without it the server binds the subscription to the caller's OWN
        run — the dev run by default, or the caller's PERSONAL (@me) deploy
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
        """
        key_str = self._monitor_key_to_string(key)
        ref_counts = self._monitor_keys.get(key_str)
        if ref_counts is None:
            ref_counts = {}
            self._monitor_keys[key_str] = ref_counts

        # Increment reference counts
        for t in types:
            ref_counts[t] = ref_counts.get(t, 0) + 1

        # Send merged types to server — rollback on failure. In the key's
        # turn, with the types the key holds when the request goes out
        try:
            await self._sync_monitor_in_turn(key_str, lambda: self._sync_monitor(key, ref_counts))
            # The server holds this key's subscription now, so a pending
            # restore retry has nothing left to do
            if self.is_connected():
                self._cancel_monitor_retry(key_str)
        except Exception:
            for t in types:
                current = ref_counts.get(t, 0)
                if current <= 1:
                    ref_counts.pop(t, None)
                else:
                    ref_counts[t] = current - 1
            if not ref_counts:
                self._monitor_keys.pop(key_str, None)
            raise

    async def remove_monitor(self, key: Dict[str, Any], types: List[str]) -> None:
        """
        Remove a monitor subscription. Decrements reference counts for the
        given types. Only unsubscribes a type from the server when its count
        reaches 0.

        Args:
            key: Monitor key (must match the key used in add_monitor).
            types: Event types to unsubscribe from.
        """
        key_str = self._monitor_key_to_string(key)
        ref_counts = self._monitor_keys.get(key_str)
        if ref_counts is None:
            return

        # Decrement reference counts
        for t in types:
            current = ref_counts.get(t, 0)
            if current <= 1:
                ref_counts.pop(t, None)
            else:
                ref_counts[t] = current - 1

        # Send merged types (or unsubscribe if empty), in the key's turn
        await self._sync_monitor_in_turn(key_str, lambda: self._sync_monitor(key, ref_counts))
        # The sync landed, or nothing is left to restore: a pending restore
        # retry has nothing left to do
        if self.is_connected() or not ref_counts:
            self._cancel_monitor_retry(key_str)

        # Clean up empty keys
        if not ref_counts:
            self._monitor_keys.pop(key_str, None)

    async def clear_all_monitors(self) -> None:
        """Remove all monitor subscriptions from this client.

        Sends an empty types list for each active monitor key to unsubscribe
        on the server, then clears the local ref-count map.
        """
        self._cancel_monitor_retries()
        empty: Dict[str, int] = {}
        for key_str in list(self._monitor_keys.keys()):
            key = self._monitor_string_to_key(key_str)
            if key is not None:
                try:
                    await self._sync_monitor_in_turn(key_str, lambda key=key: self._sync_monitor(key, empty))
                except Exception:
                    pass  # Best-effort — server may have already cleared
        self._monitor_keys.clear()

    async def identify(self, client_name: str) -> None:
        """Update this connection's display name on the server.

        Useful when an app plugin loads and wants the server monitor to show
        a more descriptive name instead of the generic client name sent at
        auth time.

        Args:
            client_name: The new display name for this connection.
        """
        await self.call('rrext_identify', clientName=client_name)

    async def _sync_monitor(self, key: Dict[str, Any], ref_counts: Dict[str, int]) -> None:
        """Send the merged type list for a monitor key to the server."""
        if not self.is_connected():
            return

        merged_types = list(ref_counts.keys())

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
        failure and asked for again in the background (R403), so the key
        does not stay without live events until the next connection: at most
        ``_MONITOR_RESTORE_RETRY_ATTEMPTS`` times, and not at all when the
        refusal says asking again cannot help (``_MONITOR_RESTORE_FINAL_CODES``).
        This restore replaces every retry an earlier connection left, and
        stops before its next key once it is superseded (clear_all_monitors,
        logout, detach, a disconnect or a newer restore), so it never
        subscribes a key again after the registry was cleared.
        """
        self._cancel_monitor_retries()
        generation = self._monitor_restore_generation

        async def restore(key_str: str, key: Dict[str, Any]) -> None:
            # In the key's turn, with the types the key holds then; nothing when superseded meanwhile
            current = self._monitor_keys.get(key_str)
            if generation != self._monitor_restore_generation or not current:
                return
            await self._sync_monitor(key, current)

        for key_str in list(self._monitor_keys.keys()):
            if generation != self._monitor_restore_generation:
                return
            key = self._monitor_string_to_key(key_str)
            if key is None:
                continue
            try:
                await self._sync_monitor_in_turn(key_str, lambda key_str=key_str, key=key: restore(key_str, key))
            except Exception as e:
                # A newer restore or a disconnect since this one began owns the key now
                if generation != self._monitor_restore_generation:
                    return
                if self._monitor_restore_refused(key_str, e, 0):
                    self._schedule_monitor_retry(key_str, generation)

    async def _sync_monitor_in_turn(self, key_str: str, send: Callable[[], Awaitable[Any]]) -> Any:
        """
        Send one rrext_monitor request for a key in that key's turn (R403).

        The request goes out after every request queued for the key before
        it has been answered, so the server, which replaces the key's type
        set with each request it finishes and finishes them in any order,
        ends with the last one sent. ``send`` runs when the turn comes and
        reads the key's types then.

        Args:
            key_str: The key's registry string.
            send: Sends the request; its result is the turn's result.

        Returns:
            What ``send`` returned; its failure is raised.
        """
        previous = self._monitor_sync_tails.get(key_str)
        turn: 'asyncio.Future[None]' = asyncio.get_running_loop().create_future()
        self._monitor_sync_tails[key_str] = turn

        def done(_: Any = None) -> None:
            if not turn.done():
                turn.set_result(None)
            if self._monitor_sync_tails.get(key_str) is turn:
                self._monitor_sync_tails.pop(key_str, None)

        try:
            if previous is not None:
                await asyncio.shield(previous)
            return await send()
        finally:
            # Cancelled while still waiting: the turn ends when the one before it does, so the order holds
            if previous is not None and not previous.done():
                previous.add_done_callback(done)
            else:
                done()

    def _monitor_restore_refused(self, key_str: str, error: Exception, attempt: int) -> bool:
        """
        Report a refused monitor restore and say whether to ask again (R403).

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
        if isinstance(code, str) and code in _MONITOR_RESTORE_FINAL_CODES:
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

        A caller's debug callback that raises must not end a retry (R403),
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
        Start asking for a refused monitor restore again (R403).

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
        Wait before the next ask for a refused restore (R403).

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
        Ask for a refused monitor restore again until it lands (R403).

        Each refusal doubles the wait, up to ``_MONITOR_RESTORE_RETRY_MAX``,
        and is reported (``_monitor_restore_refused``), which also ends the
        retry after the last attempt or on a refusal asking again cannot
        change. It stops, too, when its entry was cancelled or replaced, when
        a newer restore or a disconnect moved the generation on, when the key
        was dropped, or when the connection is gone.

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

        def sendable() -> Optional[Dict[str, int]]:
            # Whether the retry may still send, read when its turn comes
            current = self._monitor_keys.get(key_str)
            authenticated = getattr(self, '_authenticated', True)
            return current if live() and current and self.is_connected() and authenticated else None

        async def send(key: Dict[str, Any]) -> bool:
            current = sendable()
            if current is None:
                return False
            await self._sync_monitor(key, current)
            return True

        attempt = 1
        try:
            while True:
                if await self._monitor_retry_wait(self._monitor_retry_delay(attempt), retry.stop) or not live():
                    return
                key = self._monitor_string_to_key(key_str)
                if key is None or sendable() is None:
                    return
                try:
                    sent = await self._sync_monitor_in_turn(key_str, lambda key=key: send(key))
                except Exception as e:
                    if not live() or not self._monitor_restore_refused(key_str, e, attempt):
                        return
                    attempt += 1
                    continue
                if live() and sent:
                    self._report_monitor_restore(f'Monitor {key_str} restored on a retry')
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
            return f't:{key["token"]}'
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
