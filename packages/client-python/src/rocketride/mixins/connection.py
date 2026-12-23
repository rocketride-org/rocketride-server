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
Connection Management for RocketRide Client.

This module handles connecting to and disconnecting from RocketRide servers.
It manages the WebSocket connection lifecycle, authentication, and status tracking.

The connection system automatically handles:
- WebSocket connection establishment
- Authentication with your credential (API key, Zitadel access_token, or rr_ user token)
- Connection status tracking
- Automatic reconnection on disconnects (when persist=True)
- Graceful disconnection and cleanup

Usage:
    client = RocketRideClient(uri="http://localhost:8080")
    result = await client.connect("your_api_key")
    # result is a ConnectResult with full user identity and organizations

    if client.is_connected():
        # Do work with the client
        pass

    await client.disconnect()
"""

# Design: Physical connect/disconnect live in _internal_connect and _internal_disconnect.
# Non-persist mode: connect() and disconnect() call those directly.
# Persist mode: connect() uses _attempt_connection (first attempt inline); retries and
# reconnect-on-disconnect are scheduled via _schedule_reconnect / _attempt_reconnect.

import asyncio
import inspect
import ipaddress
import os
import re
import socket
import urllib.parse
from contextvars import ContextVar
from typing import Any, Dict, Optional
from ..core import (
    DAPClient,
    TransportWebSocket,
    CONST_DEFAULT_WEB_HOST,
    CONST_DEFAULT_WEB_PORT,
    CONST_DEFAULT_WEB_PROTOCOL,
)
from ..core.constants import WIRE_PROTOCOL
from ..core.transport import transport_is_draining, wait_for_drain
from ..core.transport_websocket import _without_userinfo
from ..core.exceptions import AuthenticationException
from ..types.client import ConnectResult

# Exact text the server sends when it receives an empty credential.
_NO_AUTH_MESSAGE = 'No authorization provided'
_NO_AUTH_HINT = (
    'No API key was sent. Set ROCKETRIDE_APIKEY or pass auth when you create the client. '
    'A local engine accepts any non-empty value unless RR_APIKEY is set on the engine. '
    'RocketRide Cloud needs a key: run `rocketride login`.'
)
# How the server's refusals that are no verdict on the key begin: none sent, a connection that used up its
# logins, a check that failed on the server's side, and a server whose own key is set in the wrong variable.
_NOT_THE_KEY = (
    _NO_AUTH_MESSAGE,
    'Too many authentication attempts',
    'Bad request',
    'This server reads its API key from RR_APIKEY',
)
# What a refused key leads with, whatever the server's own words (each server words it its own way); theirs follow.
_KEY_REJECTED_MESSAGE = 'API key rejected (expired, revoked or for another host)'
_KEY_REJECTED_HINT = (
    'Set ROCKETRIDE_APIKEY (ROCKETRIDE_DEPLOY_APIKEY for CLI deployment commands such as `deploy` and `app deploy`), '
    'or the key you pass in, to a current key for this server. '
    'RocketRide Cloud: run `rocketride login --apikey ""` for a new one '
    '(add `--deploy --uri <uri>` for the deployment key).'
    ' If a sandbox or proxy injects the key as an Authorization header, renew that key instead.'
)


def _authorization(key: Optional[str], uri: str) -> Optional[str]:
    """
    The key as the WebSocket handshake's ``Authorization`` header value, or None.

    Only on ``wss://`` or this machine (plain ``ws://`` elsewhere goes out before any TLS), never for
    a ``cd_`` code, a key no header can carry, or an address whose user info is its own header.

    Args:
        key: The credential the next login sends.
        uri: The WebSocket address the socket opens.

    Returns:
        ``Bearer <key>``, or None.
    """
    address = urllib.parse.urlsplit(uri or '')
    host = address.hostname or ''
    try:
        ip = ipaddress.ip_address(host)
        mapped = getattr(ip, 'ipv4_mapped', None)
        local = ip.is_loopback or bool(mapped and mapped.is_loopback)
    except ValueError:
        # The other spellings of an IPv4 address (127.1, 0x7f.0.0.1, 2130706433), read as the system and
        # the TypeScript client's URL parser read them
        try:
            local = bool(host) and socket.inet_aton(host)[0] == 127
        except OSError:
            local = host == 'localhost'
    if '@' in address.netloc or (address.scheme != 'wss' and not local):
        return None
    key = (key or '').strip()
    return f'Bearer {key}' if re.fullmatch(r'[\x21-\x7e]{1,4096}', key) and not key.startswith('cd_') else None


#: The attach this task belongs to, as a MARK: one object per attach, never the client.
#:
#: A context variable because the attach awaits the application's own handlers inline -- a
#: handshake that fails dispatches ``on_disconnected`` from inside
#: ``TransportWebSocket.connect``, on this very task -- and such a handler is free to call
#: ``attach()`` again, or to delegate it to a child task, which inherits this. Both run while
#: the gate is held, so both have to be let THROUGH it; waiting would be waiting for
#: themselves.
#:
#: A mark rather than the client, because inheritance has no end of its own. The attach
#: creates the receive task (``TransportWebSocket.connect``), and the receive task creates
#: every message task, so a value that said no more than "this client is attaching" was
#: copied into the whole connection and left every handler holding a bypass for good: two
#: handlers attaching during a LATER drain both walked past the gate, which is the case the
#: gate exists for. Resetting the variable cannot reach those copies. The client keeps the
#: mark of the attach that is inside its gate right now, so the permission dies with the
#: attach that granted it, and an inherited mark matches nothing afterwards.
ATTACH_IN_FLIGHT: ContextVar[Any] = ContextVar('rocketride_attach_in_flight', default=None)

#: The reconnect task whose recovery callback is running, for this task or any it started.
#: ``_do_reconnect`` awaits ``on_connect_error`` inline, and a callback that attaches or
#: detaches must not cancel the retry it is running in. Excluding ``current_task()`` covers
#: the callback itself and nothing it delegates: ``await asyncio.create_task(attach())``
#: inside the callback is a task of its own, and it cancelled the parent -- which killed
#: its own handshake with it, since the parent's cancellation reached the child it was
#: awaiting, and left nothing scheduling another attempt. Identity by task is the wrong
#: key for anything a caller may delegate; the context is.
RECOVERY_SCOPE: ContextVar[Any] = ContextVar('rocketride_recovery_scope', default=None)


class ConnectionMixin(DAPClient):
    """
    Handles connection and disconnection to RocketRide servers.

    This mixin provides the fundamental connection management capabilities
    for the RocketRide client. It manages WebSocket connections, handles
    authentication, and tracks connection status.

    Key Features:
    - Establishes secure WebSocket connections to RocketRide servers
    - Single connect(credential) call authenticates and returns ConnectResult
    - Tracks connection status for reliable operations
    - Automatic reconnection on disconnect (when persist=True)
    - Provides graceful connection cleanup
    """

    #: One attach at a time; made on first use, inside the loop that will own it. Declared
    #: here rather than in ``__init__`` so that a subclass which does not call it -- the test
    #: doubles for this path, and any client that builds its own state -- reads None instead
    #: of raising, and makes the gate when it first attaches.
    _attach_gate: Optional[asyncio.Lock] = None

    #: The mark of the attach that holds the gate right now, or None between attaches. What
    #: makes an inherited ``ATTACH_IN_FLIGHT`` worthless once its attach has returned.
    _attach_scope: Optional[Any] = None

    #: How many times ``detach()`` has been ASKED for. An attach that waits -- for a drain,
    #: then for the gate -- compares this across the wait, because the desired state cannot
    #: answer the question: ``on_disconnected`` sets it to ``detached`` for any client built
    #: with ``persist=False``, so an ordinary drop during the wait looked exactly like the
    #: caller asking to be detached, and the attach abandoned a connection nobody had
    #: cancelled -- returning with no transport, with a ``login()`` behind it going on into
    #: ``request()``. Only ``detach()`` moves this, so only a detach stops an attach.
    #: Declared on the class so a subclass that does not call ``__init__`` reads 0.
    _detach_requests: int = 0

    #: The key the socket being opened carries on its handshake ('' is none); None is the client's own.
    _attach_key: Optional[str] = None
    #: The client's key was given for another address, or refused here: no socket carries it until a login adopts one.
    _key_elsewhere: bool = False
    #: The ``Authorization`` the open socket's handshake carried, and the userToken that key earned on it.
    _handshake_auth: Optional[str] = None
    _handshake_token: Optional[str] = None
    #: The key ``connect()``'s login sends, for the socket its ``attach()`` opens.
    _connect_credential: Optional[str] = None

    def __init__(self, persist: bool = False, max_retry_time: Optional[float] = None, **kwargs):
        """
        Initialize connection management.

        Args:
            persist: Enable automatic reconnection on disconnect.
            max_retry_time: Deprecated — accepted but ignored. Reconnection
                uses linear backoff (0.25s increments, 15s cap) and never gives up.
            **kwargs: Additional arguments passed to parent class.
        """
        super().__init__(**kwargs)
        self._persist = persist
        # Desired state model — replaces old flag soup
        self._desired_state: str = 'detached'  # 'detached' | 'attached' | 'authenticated'
        self._authenticated: bool = False
        self._reconnect_timer: Optional[asyncio.Task] = None
        self._current_reconnect_delay: float = 0.25  # seconds; +0.25 per failure, cap 15s

    def _bind_transport(self, transport: Any) -> None:
        """
        Bind this client's handlers, with the disconnect callback carrying its own transport.

        ``on_disconnected`` is a public, bound method, so a transport could not tell this
        client WHICH socket had closed and the handler had to infer it from the state. That
        inference is wrong in one window: a replacement that is still handshaking is not
        connected yet, so when the old socket's drain finished during that handshake, the
        event looked like the replacement's own disconnect and cleared a transport that was
        about to be live -- leaving ``attach()`` to return holding nothing.

        The transport that fires it is known at bind time, so it is passed instead of
        guessed. The public handler still receives exactly what it always did.
        """
        super()._bind_transport(transport)

        async def closed(reason: Optional[str] = None, has_error: bool = False) -> None:
            await self._transport_closed(transport, reason, has_error)

        transport.bind(on_disconnected=closed)

    async def _transport_closed(self, source: Any, reason: Optional[str] = None, has_error: bool = False) -> None:
        """
        One transport reporting its own close, by name rather than by guesswork.

        A socket this client no longer holds has nothing to say about the client's state:
        its close must not clear the transport that replaced it, nor report a disconnect to
        the application, which is not disconnected. What DOES belong to it is its requests:
        they can never be answered, because a closing socket discards what it receives, so
        with ``request_timeout`` unset -- the default -- their callers would wait for ever.

        Args:
            source: The transport whose close this is.
            reason: Why it closed.
            has_error: Whether it closed on an error.
        """
        if source is not self._transport:
            stranded = self._fail_requests_not_on(
                self._transport, 'Connection closed; the request was sent on a connection that has been replaced'
            )
            self.debug_message(
                'Ignoring a disconnect from a transport this client has already replaced'
                + (f'; failed {stranded} request(s) sent on it' if stranded else '')
            )
            return
        await self.on_disconnected(reason, has_error)

    async def on_connected(self, connection_info: Optional[str] = None) -> None:
        """Handle transport-level connection event (before auth)."""
        await super().on_connected(connection_info)

    async def on_disconnected(self, reason: Optional[str] = None, has_error: bool = False) -> None:
        """
        Handle transport disconnection.

        Clears transport and auth state, chains to parent, then consults
        ``_desired_state`` to decide whether to reconnect.

        This is the handler for the transport the client HOLDS. Which transport a close belongs to
        is answered by ``_transport_closed``, the callback each transport is bound to, so nothing
        here has to infer it from the state -- an inference that was wrong while a replacement was
        still handshaking. An older socket's close never reaches this method; its requests are
        failed there, and the application is told nothing, because the client is not disconnected
        and clearing here would null a live transport and its authentication,
        and with ``persist=False`` the client would lose the reference to a socket that is still
        open. It is not reported to the caller's handler either: the client is not disconnected, and
        saying so would be false.

        What does belong to the old socket is its requests. They cannot be answered -- it
        discards what it receives while it drains -- and returning here skips the cleanup in
        ``DAPClient.on_disconnected``, so with ``request_timeout`` unset, the default, their
        callers waited for ever. They are failed by name, and only they: the replacement is
        working and its own requests are left alone (``_fail_requests_not_on``).
        """
        self._transport = None
        self._connect_result = None
        self._authenticated = False

        await super().on_disconnected(reason, has_error)

        # Reconnect engine: honour _desired_state
        if self._desired_state == 'detached':
            return
        if not self._persist:
            self._desired_state = 'detached'
            return
        if self._reconnect_timer and not self._reconnect_timer.done():
            return  # engine already active

        self._current_reconnect_delay = 0.25
        self._schedule_reconnect()

    # =========================================================================
    # INTERNAL HELPERS
    # =========================================================================

    async def _internal_attach(self, timeout: Optional[float] = None) -> None:
        """Create transport if needed and open the WebSocket. No auth.

        A transport that has begun closing is never connected on again. It would look available --
        it is still connected while it drains, by design, so that handlers in flight can finish
        replying -- but the drain discards what arrives, and when it finishes its teardown clears
        this client's transport, which would clear a connection made in the meantime. So the drain
        is waited out and the next attach starts on a new transport. ``is_attached()`` answering
        False for a draining transport is what brings a caller here instead of returning early,
        which is why this is the place that has to be careful.
        """
        # One connection attempt per transport, and this is the place to ask -- BEFORE the drain
        # wait and before a transport is made. A scheduled reconnect sleeps through whatever
        # happens next, so by the time it wakes an explicit attach may already have opened a
        # transport, and this method would connect over it: the transport is neither None nor
        # draining, so the branch below leaves it alone. TransportWebSocket.connect() then replaces
        # `_websocket` and `_receive_task` without closing the first, and when that orphaned
        # receive task ends its teardown clears this client's transport -- taking down the
        # connection that was working.
        #
        # Asked here rather than after the branch below, which is where it was first written and
        # wrong: a transport made two lines above has nothing to say about whether we are attached,
        # and the answer there comes from whatever the constructor left behind. A DRAINING
        # transport answers False by design (is_attached), which is what brings a caller here at
        # all, so this returns early only for a connection that is genuinely live.
        # How many detaches had been asked for when this attach began. A detach that arrives
        # LATER wins, or the attach would open a socket nobody holds -- `is_attached()` then
        # answers True after `detach()` has returned, and nothing closes it until the next
        # detach or a server-side drop. Counted rather than read off `_desired_state`, which
        # cannot tell the two apart: `on_disconnected` sets that to `detached` for every
        # client built with `persist=False`, so an ordinary drop during the wait read as a
        # cancellation and the attach gave up on a connection nobody had cancelled.
        detaches = self._detach_requests
        if self.is_attached():
            return
        if transport_is_draining(self._transport):
            await wait_for_drain(self._transport)
        if self._detach_requested_since(detaches):
            return
        # One attempt at a time from here on, and the gate is taken HERE -- after the drain wait,
        # never around it. Two independent callers that attach during one drain both get past the
        # check above, because a draining transport is not attached, and both wake from the shared
        # drain in the same pass of the loop. The first makes a transport and suspends in the
        # handshake; the second then finds a transport that is neither None nor draining, leaves it
        # alone and connects over it, and `TransportWebSocket.connect` replaces `_websocket` and
        # `_receive_task` without closing the first -- leaving a socket and a receive task running
        # that nothing holds. Asking `is_attached()` again cannot fix that by itself: a handshake
        # still in flight answers False. The gate is what makes the second question meaningful.
        #
        # After the wait, because nothing may hold the gate while a drain runs: a message handler
        # of the draining transport must not wait for that drain (``wait_for_drain``), and it would
        # be waiting for it all the same if an independent caller held the gate across it.
        # Inside the gate already? Then this is the attach's own inline callback, or a task
        # that callback started, and it is let through rather than made to wait for itself.
        # The mark is compared against the one this client is holding, so a task that merely
        # INHERITED a mark from an attach that has since finished -- the receive task, and
        # every message task it starts -- carries nothing that matches.
        scope = self._attach_scope
        if scope is not None and ATTACH_IN_FLIGHT.get() is scope:
            await self._connect_a_transport(timeout)
            return
        if self._attach_gate is None:
            self._attach_gate = asyncio.Lock()
        async with self._attach_gate:
            # Asked again: the gate can be held for as long as another caller's handshake
            if self._detach_requested_since(detaches):
                return
            mark = object()
            self._attach_scope = mark
            token = ATTACH_IN_FLIGHT.set(mark)
            try:
                await self._connect_a_transport(timeout)
            finally:
                ATTACH_IN_FLIGHT.reset(token)
                self._attach_scope = None

    def _detach_requested_since(self, detaches: int) -> bool:
        """
        Whether ``detach()`` has been asked for since an attach began.

        Args:
            detaches: ``_detach_requests`` as it stood when that attach began.

        Returns:
            True when the caller has asked to be detached since.
        """
        return self._detach_requests != detaches

    async def _connect_a_transport(self, timeout: Optional[float] = None) -> None:
        """Open the socket, on a new transport when the one held is gone or closing.

        Reached only through ``_internal_attach``, which owns the gate that keeps it to one caller
        at a time. The attachment question is asked again here because the answer can have changed
        while this caller waited -- first for a drain, then for the gate -- and what it waited for
        is another caller doing exactly this.

        Args:
            timeout: Optional handshake timeout in milliseconds.
        """
        if self.is_attached():
            return
        if self._transport is None or transport_is_draining(self._transport):
            # A new socket carries no authentication. Normally `on_disconnected` clears these when
            # the old transport finishes, but a message handler of the DRAINING transport gets here
            # first -- it does not wait, by design -- so the old socket's `_authenticated` would
            # still be set and `login()` would return its cached `_connect_result` without sending
            # `auth` on the new connection at all.
            self._authenticated = False
            self._connect_result = None
            # The key also rides the handshake as an Authorization header: a sandbox or proxy that holds the
            # real key can rewrite a header, never a WebSocket message. A public client never signs in: none
            key = self._attach_key
            if key is None:
                key = '' if self._key_elsewhere else getattr(self, '_apikey', None)
            self._handshake_auth = None if getattr(self, '_public', False) else _authorization(key, self._uri)
            self._handshake_token = None
            headers = {'Authorization': self._handshake_auth} if self._handshake_auth else None
            self._transport = TransportWebSocket(uri=self._uri, headers=headers)
            self._bind_transport(self._transport)
        await DAPClient.connect(self, timeout)

    async def _internal_login(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Send the ``auth`` DAP command over the open transport."""
        # A login is a new monitor session; its replay restores every monitor (R403)
        self._monitor_session_ends()
        # `protocol` names the wire protocol this SDK speaks: the server refuses
        # a login whose protocol it does not speak (TASK_VERSION_MISMATCH)
        auth_args: Dict[str, Any] = {'auth': self._apikey or '', 'protocol': WIRE_PROTOCOL}
        if getattr(self, '_client_display_name', None):
            auth_args['clientName'] = self._client_display_name
        if getattr(self, '_client_display_version', None):
            auth_args['clientVersion'] = self._client_display_version

        request = {
            'type': 'request',
            'command': 'auth',
            'seq': self._next_seq(),
            'arguments': auth_args,
        }
        # The socket this login goes out on, for the refusal below
        sent_on = self._transport
        try:
            response = await self.request(request, timeout=timeout)
        except Exception:
            raise
        if not response.get('success', False):
            # The server ends a connection once it has refused its login (a bad credential, a protocol it does
            # not speak, too many attempts) and discards whatever arrives on it meanwhile. Its close is begun
            # here as well, so the next login opens a new connection instead of sending its credential into
            # this one, where nothing answers it. Not awaited: the close reports itself through
            # on_disconnected as the server's own close does, and a login that follows waits it out
            if sent_on is not None and sent_on.is_connected():
                sent_on.disconnect()
            # The refused key rides no later handshake (a reconnect, an attach()) until a login adopts one
            self._key_elsewhere = True
            message = response.get('message', 'Authentication failed')
            result: Dict[str, Any] = {'message': message}
            sent = str(auth_args['auth'] or '').strip()
            if message == _NO_AUTH_MESSAGE and not sent:
                result['hint'] = _NO_AUTH_HINT
            elif (
                sent
                and not sent.startswith('cd_')
                and not response.get('code')
                and not message.startswith(_NOT_THE_KEY)
            ):
                # A refusal with no code is the key's. A coded one (a protocol the server does not speak), the
                # _NOT_THE_KEY ones and a refused sign-in code (cd_) keep the server's text alone
                result = {'message': f'{_KEY_REJECTED_MESSAGE}. Server said: {message}', 'hint': _KEY_REJECTED_HINT}
            error = AuthenticationException(result)
            if 'hint' in result and hasattr(error, 'add_note'):
                # Python 3.11+: an uncaught traceback prints the hint under the message.
                error.add_note(result['hint'])
            raise error

        auth_body = response.get('body') or {}
        self._connect_result = auth_body  # type: ignore[assignment]
        self._authenticated = True

        # Store userToken for future reconnects
        if auth_body.get('userToken'):
            # Earned by this socket's handshake key: the same account, so a later login with it keeps the socket
            if self._handshake_auth and self._handshake_auth == _authorization(self._apikey, self._uri):
                self._handshake_token = auth_body['userToken']
            self._apikey = auth_body['userToken']

        connection_info = self._transport.get_connection_info() if self._transport else None
        await super().on_connected(connection_info)
        return auth_body

    def _monitor_session_ends(self) -> None:
        """
        End the monitor session before the auth or the transport changes (R403).

        No restore retry or reconcile may ask after a deauth (the server
        ends an unauthenticated socket that does), nor on a transport that
        replaced this one; the next login restores every monitor. The
        session belongs to the event mixin (``_end_monitor_session``), which
        a client without it does not have.
        """
        end = getattr(self, '_end_monitor_session', None)
        if end is not None:
            end()

    async def _internal_logout(self) -> None:
        """Send ``deauth`` DAP command to revert to unauthenticated."""
        self._monitor_session_ends()
        if not self._authenticated or not self._transport or not self._transport.is_connected():
            return
        try:
            request = {'type': 'request', 'command': 'deauth', 'seq': self._next_seq(), 'arguments': {}}
            await self.request(request, timeout=5000)  # ms: a silent server must not block disconnect()
        except Exception:
            pass  # Best-effort
        self._connect_result = None
        self._authenticated = False

    async def _internal_disconnect(self) -> None:
        """Close the transport, and wait for the close unless we are what it waits for.

        ``disconnect()`` is safe to call twice, and that is what makes this careful: a second
        call while the first drain runs returns THAT task rather than starting another. So a
        message handler of the draining transport that calls ``detach()`` -- which it can,
        because a transport stays connected while it drains so handlers in flight can finish
        replying -- used to await the drain that is gathering it, with the drain waiting for the
        handler. Both waited for good.

        ``wait_for_drain`` is the one place that knows the two rules for waiting on a drain: a
        handler of this transport does not wait, and every other caller waits behind a shield,
        so cancelling a ``detach()`` cannot cancel the shared teardown mid-socket. A drain that
        fails reports itself through the disconnect handler, there as here.
        """
        transport = self._transport
        if transport is None:
            return
        # What it hands back is kept: ``TransportBase.disconnect`` declares a task return,
        # and a transport is free to give back its teardown without keeping it in
        # ``_drain_task`` -- in which case this reference is the only one in existence.
        # Dropped, the detach returned before the close it had just asked for, and a
        # transport whose ``disconnect`` is a plain coroutine would never have closed at all.
        pending = transport.disconnect()
        await wait_for_drain(transport, pending, raise_failure=True)

    def _clear_reconnect_timer(self) -> None:
        """
        Cancel the reconnect task if active, unless it is the task asking.

        ``_do_reconnect`` owns ``_reconnect_timer`` while it runs, and it awaits the caller's
        ``on_connect_error`` handler inline. A handler that calls ``attach()`` or ``detach()`` would
        therefore cancel the very task it is running in: the cancellation lands at the next
        suspension inside the new connection attempt, and ``_schedule_reconnect`` at the end of that
        except branch never runs, so nothing is left retrying. The running task is left alone -- it
        manages this field itself, and its own ``_desired_state`` checks honour a detach -- while an
        independent sleeping retry is still cancelled, which is the case this exists for.
        """
        timer = self._reconnect_timer
        if timer is None or timer.done():
            return
        # The retry asking through its own recovery callback, or through a task that callback
        # started: either way it must not be cancelled, and a child task is not `current_task()`
        if timer is asyncio.current_task() or RECOVERY_SCOPE.get() is timer:
            return
        timer.cancel()
        self._reconnect_timer = None

    def _schedule_reconnect(self) -> None:
        """Schedule a reconnect attempt, unless the caller has asked to be detached.

        Asked in the one place every caller passes through. The case that needs it is a recovery
        callback that detaches: ``_do_reconnect`` awaits ``on_connect_error`` inline and then
        schedules the next attempt, and since that callback no longer cancels the task running
        it (``_clear_reconnect_timer``), a detach inside it used to be followed by a retry that
        woke up and opened a socket nobody had asked for.
        """
        if self._desired_state == 'detached':
            self._reconnect_timer = None
            return
        self.debug_message(f'Scheduling reconnect in {self._current_reconnect_delay}s')
        self._reconnect_timer = asyncio.create_task(self._do_reconnect())

    async def _do_reconnect(self) -> None:
        """Reconnect engine: sleep, re-attach, optionally re-login."""
        await asyncio.sleep(self._current_reconnect_delay)
        # A detach that arrived while this attempt slept is honoured BEFORE a socket is opened.
        # The check after the attach cannot stand in for this one: by then the socket exists,
        # and the detach has already run and found nothing to close.
        if self._desired_state == 'detached':
            self._reconnect_timer = None
            return
        try:
            await self._internal_attach()
            if self._desired_state == 'detached':
                self._reconnect_timer = None
                # A detach DURING the handshake found a transport that was not connected yet,
                # so it closed nothing. This attempt opened the socket; this attempt closes it.
                await self._internal_disconnect()
                return

            if self._desired_state == 'authenticated':
                await self._internal_login()
                if self._desired_state == 'detached':
                    self._reconnect_timer = None
                    return

            # Success is only success if the socket this attempt opened is still there. The attach
            # and the login both await, and a drop during either one runs on_disconnected, which
            # clears the transport -- so declaring success here without looking would reset the
            # backoff and clear the timer for a connection that is already gone, leaving nothing
            # retrying. That is the failure this whole path exists to prevent, so it is checked
            # rather than assumed.
            if not self.is_attached():
                raise ConnectionError('the connection was lost again while reconnecting')

            # Success — reset backoff
            self._reconnect_timer = None
            self._current_reconnect_delay = 0.25
            self.debug_message('Reconnect successful')
        except AuthenticationException as e:
            # Auth rejected — downgrade to attached, stop retrying auth
            if self._desired_state == 'detached':
                self._reconnect_timer = None
                return
            self._desired_state = 'attached'
            self._reconnect_timer = None
            await self._recover(e)
        except Exception as e:
            if self._desired_state == 'detached':
                self._reconnect_timer = None
                return
            # Transient failure — linear backoff, cap at 15s
            self._current_reconnect_delay = min(self._current_reconnect_delay + 0.25, 15.0)
            await self._recover(e)
            # A handler that detached is honoured by _schedule_reconnect, which asks before it
            # schedules: the handler no longer cancels the task it is running in, so this line
            # is reached after a detach rather than skipped by its cancellation.
            self._schedule_reconnect()  # replaces timer

    async def _recover(self, error: BaseException) -> None:
        """
        Await the caller's recovery callback, inside this retry's own scope.

        The scope is what keeps a callback -- or anything it starts -- from cancelling the retry
        it is running in (``_clear_reconnect_timer``). It names the task rather than the client,
        so a retry that has since been replaced is still cancellable by the next caller.

        Args:
            error: What to report.
        """
        token = RECOVERY_SCOPE.set(asyncio.current_task())
        try:
            await self.on_connect_error(error)
        finally:
            RECOVERY_SCOPE.reset(token)

    # =========================================================================
    # PUBLIC API — TRANSPORT
    # =========================================================================

    async def attach(self, uri: Optional[str] = None, *, timeout: Optional[float] = None) -> None:
        """
        Attach to a RocketRide server (open WebSocket, no auth).

        If ``uri`` is provided and differs from the current URI, detaches
        first. If already attached to the same URI, this is a no-op.
        """
        moved = False
        if uri:
            normalised = self._get_websocket_uri(uri) if hasattr(self, '_get_websocket_uri') else uri
            if normalised != self._uri:
                moved = True
                if self.is_attached():
                    await self.detach()
                else:
                    self._desired_state = 'detached'
                self._set_uri(normalised)
        if self.is_attached():
            if self._desired_state == 'detached':
                self._desired_state = 'attached'
            return
        if self._desired_state == 'detached':
            self._desired_state = 'attached'
        # An explicit attach supersedes a retry that is still sleeping: leaving the timer alone
        # left a second attempt to wake up behind this one and connect over the transport this
        # call opens. Cancelled before connecting, not after, so the window is this method's own.
        self._clear_reconnect_timer()
        # The handshake carries the key the next login() sends, so that login keeps this socket. A key held
        # from another address, or refused here, does not ride: then only the key connect() sends does
        if moved:
            self._key_elsewhere = True
        if self._authenticated:
            self._attach_key = None
        elif self._key_elsewhere:
            self._attach_key = (self._connect_credential or '').strip()
        else:
            self._attach_key = self._resolve_credential(self._connect_credential)
        try:
            await self._internal_attach(timeout)
        finally:
            self._attach_key = None

    async def detach(self) -> None:
        """Detach from the server (close WebSocket, cancel reconnection).

        Counted, because an attach that is waiting has to tell a detach the caller ASKED for
        from the same desired state reached by a drop on a ``persist=False`` client.
        """
        self._detach_requests += 1
        self._desired_state = 'detached'
        self._clear_reconnect_timer()
        self._monitor_session_ends()
        self._authenticated = False
        self._connect_result = None
        if self._transport and self._transport.is_connected():
            await self._internal_disconnect()

    def is_attached(self) -> bool:
        """True when the transport is connected and not closing (regardless of auth).

        A transport whose disconnect has begun answers False here even though it is still
        connected: it is no longer something to start work on, and answering True made attach()
        return early after a dropped call, so the login that followed went into a socket that
        discards what it receives.
        """
        if self._transport is None or not self._transport.is_connected():
            return False
        return not transport_is_draining(self._transport)

    # =========================================================================
    # PUBLIC API — AUTH
    # =========================================================================

    def _resolve_credential(self, credential: Optional[str] = None) -> str:
        """Resolve and strip the credential: call > set_env > stored > process env."""
        # The credential: this call's, else the key the last set_env() gave, else the one the client holds (its auth
        # until a login replaces it with that login's credential or userToken), else the process environment's
        resolved = (
            credential
            or getattr(self, '_env_apikey', None)
            or getattr(self, '_apikey', None)
            or os.environ.get('ROCKETRIDE_APIKEY', '')
        )
        # Whitespace around a key is never part of it: a .env saved on Windows or a key mounted from a secret file
        # ends it with a line break, which the server never matches. Whitespace inside it is kept
        if isinstance(resolved, str):
            resolved = resolved.strip()
        return resolved

    async def login(
        self,
        credential: Optional[str] = None,
        *,
        uri: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> ConnectResult:
        """
        Authenticate over an attached transport.

        If ``uri`` is provided and differs, detaches and re-attaches first.
        If ``credential`` is provided and differs from the current credential,
        logs out (best-effort) before logging in with the new credential.
        If already authenticated with the same credential, this is a no-op.

        A refused login raises ``AuthenticationException``, and the server ends
        that connection: the client closes it too, and the next ``login()``
        opens a new one. Until then the client is attached only, so a
        persistent client reconnects without sending the refused credential
        again. The server allows a connection five logins
        (``CONST_AUTH_MAX_ATTEMPTS_PER_CONN``); the sixth is refused.

        A login with another key than the open socket was opened with opens a
        new socket; requests still pending on the old one fail.
        """
        resolved = self._resolve_credential(credential)

        # Not signed in: this login's key is the client's from here on; a socket that never opens puts the
        # old one back, as in the TypeScript client. The socket this login opens carries this key
        previous = self._apikey
        set_here = not self._authenticated
        if set_here:
            self._set_auth(resolved)
        self._attach_key = resolved or ''
        try:
            # URI change → detach; the ensure-attached step below opens the new address
            if uri:
                normalised = self._get_websocket_uri(uri) if hasattr(self, '_get_websocket_uri') else uri
                if normalised != self._uri:
                    await self.detach()
                    self._set_uri(normalised)
                    self._key_elsewhere = True

            # Ensure attached. A detach the caller asks for from here on cancels this login
            detaches = self._detach_requests
            if not self.is_attached():
                await self._internal_attach(timeout)
        except BaseException:
            self._set_auth(previous)
            raise
        finally:
            self._attach_key = None

        # An explicit login supersedes a retry still sleeping, as an explicit attach does: the close of a
        # refused login schedules one on a persistent client, and it would wake to log in again on the
        # connection this login is about to authenticate. Asked after the attach, which can wait out that close.
        #
        # Not when a retry has already logged in with this same credential. `_authenticated` is cleared when a
        # connection is lost and set only by an accepted login, so with a retry still running it means that
        # retry's login was accepted and it is now restoring the monitors and telling the connection listeners.
        # This call is about to return that login's result as its own, and cancelling the retry there would
        # leave the remaining monitors unasked for and the listeners untold. The retry is left to finish. The
        # session's credential is the one it logged in with, or the userToken the server answered with, which
        # _apikey keeps for reconnects: neither is a change. The key this call set above is not the session's,
        # so the one held before it is compared instead
        held = previous if set_here and self._apikey == resolved else self._apikey
        unchanged = resolved in (held, getattr(self, '_login_credential', None))
        if not (unchanged and self._authenticated):
            self._clear_reconnect_timer()

        # Auth change → logout first (best-effort)
        if not unchanged and self._authenticated:
            try:
                await self._internal_logout()
            except Exception:
                pass
            if self._detach_requested_since(detaches):
                raise ConnectionError('Disconnected by request')
        if not (unchanged and self._authenticated):
            self._set_auth(resolved)
            self._login_credential = resolved
            self._key_elsewhere = False

        # The server can let a handshake's key win over the message's, so a socket opened with another key
        # (or none) is opened again with this one. Not for the userToken that socket's key earned
        if (
            not self._authenticated
            and self._handshake_auth != _authorization(self._apikey, self._uri)
            and not (self._handshake_token and self._apikey == self._handshake_token)
        ):
            await self.detach()
            detaches += 1  # that detach was this login's own
            if not self._detach_requested_since(detaches):
                await self._internal_attach(timeout)

        # Already authenticated with same credential → no-op
        if self._authenticated:
            self._desired_state = 'authenticated'
            return self._connect_result or {}  # type: ignore[return-value]

        # A later login() set its own key while this one waited (that login signs in, not this one), or a detach came
        if self._apikey != resolved or self._detach_requested_since(detaches):
            raise ConnectionError('Disconnected by request')

        self._desired_state = 'authenticated'
        try:
            return await self._internal_login(timeout)
        except AuthenticationException:
            # A refused credential is refused on every connection: the client stays attached, so the
            # reconnect the refusal's close starts does not log in with it again (as the TypeScript
            # client does). Set before the close reaches on_disconnected, which reads it. A detach
            # that came in meanwhile stands
            if self._desired_state != 'detached':
                self._desired_state = 'attached'
            raise

    async def logout(self) -> None:
        """Deauthenticate: sends ``deauth`` to server, clears client auth state."""
        await self._internal_logout()
        self._desired_state = 'attached'

    def is_authenticated(self) -> bool:
        """True when the auth handshake has succeeded on the current connection."""
        return self._authenticated

    # =========================================================================
    # COMPAT API — connect() / disconnect()
    # =========================================================================

    async def connect(
        self,
        credential: Optional[str] = None,
        *,
        timeout: Optional[float] = None,
    ) -> ConnectResult:
        """
        Connect and authenticate in a single call (backward compatible).

        Wraps ``attach()`` + ``login()``. Sends the credential as the first
        DAP message and returns the full ConnectResult on success.

        A client built with ``public=True`` attaches and does NOT log in: it carries no credential
        by construction, and only the ``rrext_public_*`` commands are open to it. That is what
        ``get_server_info`` connects with, which is why it needs none.
        """
        self._current_reconnect_delay = 0.25
        if getattr(self, '_public', False):
            await self.attach(timeout=timeout)
            # Attached only. `_desired_state` stays 'attached', so a reconnect does not try to log
            # in either -- a public connection that reconnected into a login would fail there
            # instead of here.
            return ConnectResult()
        resolved = self._resolve_credential(credential)
        # Record authenticated intent (and credential) before attach() so a failed first handshake
        # on a persist=True client logs in once reconnect succeeds instead of staying attached-only.
        if getattr(self, '_persist', False):
            self._desired_state = 'authenticated'
            if not getattr(self, '_authenticated', False) or not self.is_attached():
                self._set_auth(resolved)
                self._login_credential = resolved
                self._key_elsewhere = False
        # The socket attach() opens carries the key login() is about to send on its handshake
        self._connect_credential = resolved
        try:
            await self.attach(timeout=timeout)
        finally:
            self._connect_credential = None
        return await self.login(credential, timeout=timeout)

    def get_account_info(self) -> Optional[ConnectResult]:
        """Return the ConnectResult from the last successful login()."""
        return self._connect_result

    async def disconnect(self) -> None:
        """Disconnect (backward compatible). Wraps ``logout()`` + ``detach()``."""
        try:
            await self.logout()
        except BaseException:
            # Initiate transport teardown synchronously before propagating cancellation
            # (e.g. a bounded close scope firing before deauth times out) so the open
            # socket is never abandoned.
            self._detach_requests += 1
            self._desired_state = 'detached'
            self._clear_reconnect_timer()
            self._monitor_session_ends()
            self._authenticated = False
            self._connect_result = None
            if self._transport and self._transport.is_connected():
                pending = self._transport.disconnect()
                if inspect.isawaitable(pending):
                    task = asyncio.ensure_future(pending)
                    task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            raise
        await self.detach()

    # =========================================================================
    # HELPERS
    # =========================================================================

    def get_connection_info(self) -> dict:
        """Return current connection state and URI."""
        return {
            'connected': self.is_connected(),
            'transport': 'WebSocket',
            'uri': getattr(self, '_uri', ''),
        }

    def get_apikey(self) -> Optional[str]:
        """Return the API key in use. For debugging only."""
        return getattr(self, '_apikey', None)

    @staticmethod
    def normalize_uri(uri: str) -> str:
        """Normalize a user-provided URI into a fully-formed HTTP/HTTPS URL."""
        # A bare port ('5590') names that port on this host. Without a host,
        # urlparse would read the digits as a hostname and add the default port.
        if uri and uri.isdigit():
            uri = f'{CONST_DEFAULT_WEB_HOST}:{uri}'

        if uri and '://' not in uri:
            uri = f'{CONST_DEFAULT_WEB_PROTOCOL}{uri}'

        try:
            parsed = urllib.parse.urlparse(uri)
            port = parsed.port
        except ValueError:
            # The parser's own text quotes the password, or the part of it before a raw / ? or #
            raise ValueError(f"Invalid URI '{_without_userinfo(uri)}'") from None

        # Use `is None` (not `not port`) so port=0 stays as 0 instead of
        # being silently rewritten to CONST_DEFAULT_WEB_PORT. Port 0 reaching this
        # code is a caller bug; the substitution would mask it as a connection
        # error against the wrong host.
        if port is None and 'rocketride.ai' not in (parsed.hostname or ''):
            # An IPv6 literal keeps its brackets (hostname drops them)
            hostname = f'[{parsed.hostname}]' if ':' in (parsed.hostname or '') else parsed.hostname
            if not hostname:
                raise ValueError(f"Invalid URI '{_without_userinfo(uri)}': missing hostname")
            parsed = parsed._replace(netloc=f'{hostname}:{CONST_DEFAULT_WEB_PORT}')

        return parsed.geturl()

    @staticmethod
    def _get_websocket_uri(uri: str, ws_path: str = '/task/service') -> str:
        """Normalize a user-provided URI into a fully-formed WebSocket address.

        Args:
            uri: Raw URI (bare host:port, http://, https://, ws://, wss://).
            ws_path: WebSocket endpoint path (default: '/task/service').
                     Use '/models' for the model server.
        """
        normalized = ConnectionMixin.normalize_uri(uri)
        parsed = urllib.parse.urlparse(normalized)

        ws_scheme = 'wss' if parsed.scheme in ('https', 'wss') else 'ws'
        normalized_ws_path = f'/{ws_path.lstrip("/")}'
        ws_uri = parsed._replace(scheme=ws_scheme, path=normalized_ws_path, params='', query='', fragment='')
        return ws_uri.geturl()

    def _set_uri(self, uri: str) -> None:
        """Update the server URI (internal)."""
        self._uri = self._get_websocket_uri(uri)

    def _set_auth(self, auth: str) -> None:
        """Update the authentication credential (internal)."""
        self._apikey = auth

    def set_env(self, env: Dict[str, str]) -> None:
        """
        Replace the environment map the client reads for its own connection.

        From this call on, the map's ``ROCKETRIDE_APIKEY`` (when set and not
        blank) is the credential the next ``login()`` / ``connect()`` sends when
        it is given none, ahead of the ``auth`` the client was created with.
        That is the TypeScript SDK's order at login (``credential ??
        envCredential ?? config.auth``, its ``setEnv``). A map without the key
        leaves the credential the client holds: the ``auth`` it was created
        with until a login replaces it, then the credential of its last login
        (or the ``userToken`` the server answered it with), else the process
        environment's ``ROCKETRIDE_APIKEY``. The server address is not changed: it is
        read once, when the client is created, as in TypeScript. A client on
        which ``set_env`` is never called resolves its credential as before.
        Nothing from the map is sent to a run.

        Args:
            env: The new environment map; copied, so later caller-side mutations have no effect.
        """
        self._env = dict(env)
        key = self._env.get('ROCKETRIDE_APIKEY')
        self._env_apikey = key if isinstance(key, str) and key.strip() else None

    async def request(self, request: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
        """Send a request to the RocketRide server."""
        return await super().request(request, timeout=timeout)
