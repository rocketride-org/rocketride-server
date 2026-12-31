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
MonitorCommands: DAP Event Monitoring and Subscription System.

This module implements a real-time event monitoring system for computational tasks
within a distributed debugging and execution environment. It manages event subscriptions
and forwards task-related events to interested DAP clients based on their monitoring
preferences and access permissions.

Primary Responsibilities:
--------------------------
1. Manages event subscriptions for task monitoring clients
2. Routes task events to subscribed monitors based on event types and access controls
3. Provides selective event filtering (passive, active, debug-only, or none)
4. Maintains monitor registrations with apikey-based access control
5. Handles real-time status updates and task state changes
6. Integrates with the DAP protocol for standardized event communication

Event Types Supported:
----------------------
- PASSIVE: General task status and lifecycle events
- ACTIVE: Interactive events requiring client response
- DEBUG: Debugging-specific events (breakpoints, variable changes, etc.)
- ALL: Subscribe to all event types
- NONE: Unsubscribe from all events

Architecture:
-------------
This system enables multiple clients to monitor the same task simultaneously
with different event subscription levels. It acts as an event distribution
hub that respects access permissions and client preferences.
"""

import json
import math
import time
import asyncio
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple
from ai.common.dap import DAPConn, TransportBase
from ai.account.audience import deploy_scope_of, parse_audience
from ai.account.models import (
    RUN_VIEW_OWN,
    resolve_org_permissions,
    resolve_run_permissions,
    resolve_task_permissions,
    run_view,
)
from rocketride import EVENT_TYPE, TASK_STATE, TASK_STATUS
from rocketride.core.constants import STREAM_EVENT
from .. import run_log_seal
from ..address import in_endpoint_scope
from ..engine_map import feed_of
from ai.account.app_deploy import _developer_id_of
from ai.account.roots import KIND_ME, KIND_ORG, KIND_TEAM, format_root
from ai.modules.task.address import ENDPOINT_ANY_SOURCE, build_address, refuse_team_option
from ai.modules.task.task_control import RESOLVE_ATTACH
from ai.modules.task.types import SessionChanged, TaskError, TaskPermissionDenied, require_session

#: The refusal of a monitor change whose session was replaced while it awaited (R314)
MONITOR_SESSION_CHANGED = 'The session changed while the monitor was set: set it again'

#: The event types that describe the platform, no one caller's runs: subscribed
#: and delivered only to a platform operator (``_is_platform_operator``).
#: DASHBOARD is not one of them: it needs task.monitor (``_dashboard_admitted``),
#: and only its events about the platform are an operator's
PLATFORM_WIDE_TYPES = EVENT_TYPE.OPS | EVENT_TYPE.MODEL

#: The platform-wide types no run carries: subscribed on the ``*`` wildcard only
WILDCARD_ONLY_TYPES = EVENT_TYPE.OPS | EVENT_TYPE.MODEL

#: Told when a connection's subscription gains an event type (``register_subscription_listener``)
SubscriptionListener = Callable[['MonitorCommands'], Awaitable[None]]

#: The listeners, each with the event types it is told about.
_SUBSCRIPTION_LISTENERS: List[Tuple[EVENT_TYPE, SubscriptionListener]] = []


def register_subscription_listener(event_type: EVENT_TYPE, listener: SubscriptionListener) -> None:
    """
    Register a listener told when a connection newly subscribes one of ``event_type``'s bits.

    For whatever serves an event type from outside the task server (a deployment's
    model server relay serves ``MODEL``): it sends the new subscriber the current
    state, as the server does for ``SUMMARY`` and ``TASK``, and can start the
    source it relays. The listener is awaited inside the subscription request,
    after the subscription is registered and its permission checked; what it
    raises is dropped, and the subscription stands.

    What a listener sends the connection, then or later, goes through
    ``send_server_event``, never the connection's raw ``send_event``: that is
    the path that reads the subscription, the endpoint scope and the operator
    privilege as they stand when the event leaves. A session replaced while
    the listener awaited has had its subscriptions cleared, so it is sent
    nothing unless it subscribed and qualifies itself.

    Args:
        event_type: The bits to be told about.
        listener: Called with the subscribing connection.
    """
    _SUBSCRIPTION_LISTENERS.append((event_type, listener))


def unregister_subscription_listener(listener: SubscriptionListener) -> None:
    """
    Remove a listener; one that is not registered is ignored.

    Compared by equality, not identity: a bound method is a new object each
    time it is read off its instance (``relay.subscribed is relay.subscribed``
    is False), and two reads of it compare equal.
    """
    _SUBSCRIPTION_LISTENERS[:] = [entry for entry in _SUBSCRIPTION_LISTENERS if entry[1] != listener]


_MONITOR_ARGS = frozenset(
    {
        'token',
        'projectId',
        'source',
        'pipeId',
        'teamId',
        'runKind',
        'version',
        'types',
        'listenType',
        # Retired, but known: refuse_team_option answers a non-empty one with the
        # rooted-address hint, and an empty one changes nothing
        'team',
    }
)
_MONITOR_ARG_HINTS = {
    'pipe_id': 'pipeId',
    'project_id': 'projectId',
    'team_id': 'teamId',
    'run_kind': 'runKind',
    'listen_type': 'listenType',
}


# Only import for type checking to avoid circular import errors
if TYPE_CHECKING:
    from ..task_control import TaskControl
    from ..task_server import TaskServer


def owner_key(run_kind: str, owner_id: str, project_id: str, source: str, version: Optional[int] = None) -> str:
    """
    Build the owner-scoped monitor subscription key for a run.

    Monitor keys are ALWAYS owner-scoped — there is no unscoped project
    key: a publication's run (``deploy``) is owned by its team OR its user
    (@me), a pipeline the caller sent (``dev``) by its user, so two teams'
    runs, two users' sent pipelines, and a sent-vs-published pair of the
    same pipeline all land on distinct keys and never alias. The run_kind
    SEGMENT (``TaskControl.run_kind``) is what separates a user's sent
    pipeline from that same user's run of their personal (@me) publication
    — both are user-owned, so owner_id alone would alias them.

    run_kind is a REQUIRED leading argument (mirroring the key layout) so
    a call site can never silently omit it and collapse the continua.

    A PINNED run (a version other than its rung's published one, plan 3.2)
    appends ``:<version>`` to the source, so its subscribers and the
    published-version run's never alias; the project wildcard
    (``owner_wildcard_key``) matches both.

    Args:
        run_kind (str): 'dev' | 'deploy' — the run's continuum
        owner_id (str): The run's owner — teamId for @team deploys, the org
            id for @org (and unattended @public) runs, userId for sent
            pipelines, @me deploys and a caller's @public run
        project_id (str): Project identity of the run
        source (str): Source component id of the run
        version (Optional[int]): The pinned version, or None

    Returns:
        str: The subscription key ``p.{runKind}.{ownerId}.{projectId}.{source}[:{version}]``
    """
    pinned = '' if version is None else f':{int(version)}'
    return f'p.{run_kind}.{owner_id}.{project_id}.{source}{pinned}'


def owner_wildcard_key(run_kind: str, owner_id: str, project_id: str) -> str:
    """The project-wildcard subscription key (all sources of one project).

    ``owner_key(run_kind, owner_id, project_id, '*')`` in spirit; kept as its
    own helper so every site that builds ``p.{runKind}.{ownerId}.{projectId}.*``
    shares ONE layout definition and cannot drift from ``owner_key``.
    """
    return f'p.{run_kind}.{owner_id}.{project_id}.*'


def control_key(control: 'TaskControl') -> str:
    """
    The subscription key of one control, as a subscription by its token names it.

    A subscription by token names the CONTROL, not its owner's continuum: a
    control that takes another identity in place (a publication's run become
    its caller's sent run) keeps its key, so the monitors that named it by
    token keep hearing it. Delivery still asks, per event, whether the
    connection sees the run as it is then (``run_view``, the endpoint scope).

    Args:
        control: The run.

    Returns:
        The key ``c.{controlKey}``.
    """
    return f'c.{control.key}'


def control_monitor_keys(control: 'TaskControl') -> List[str]:
    """
    The subscription keys a control's events reach, the run's own key first.

    The one definition of which monitors hear a run: event delivery merges
    the subscriptions under these keys (``_deliver_task_event``), and the ttl
    sweep keeps an isolated run its caller watches through them
    (``MonitorCommands.watches``). A key for one pipe of the run is the first
    key followed by ``.<pipeId>``. The bare ``'*'`` subscription is not among
    them: it names no run.

    Args:
        control: The run.

    Returns:
        The run's own key (:func:`owner_key`), then the project wildcard of
        its owner when that differs, then, for a pinned run, the all-sources
        key of its version, then the control's own key (:func:`control_key`).
    """
    # Step 1: the run's own key, by its owner, project, source and pinned version
    project_key = owner_key(
        control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version
    )
    keys = [project_key]

    # Step 2: every source of the owner's project
    project_wildcard_key = owner_wildcard_key(control.run_kind, control.owner_id, control.project_id)
    if project_wildcard_key != project_key:
        keys.append(project_wildcard_key)

    # Step 3: a pinned run also reaches the all-sources subscription of its version
    if control.pinned_version is not None:
        keys.append(owner_key(control.run_kind, control.owner_id, control.project_id, '*', control.pinned_version))

    # Step 4: the control itself, as a subscription by its token names it
    keys.append(control_key(control))
    return keys


_SEQ_PREFIX = '{"type": "event", "seq": 0,'


class PreparedBroadcastEvent:
    """
    Per-broadcast cache of invariant monitor routing keys and serialized JSON frames.

    Built once per fan-out (in ``TaskServer._fan_out_task_event`` /
    ``broadcast_server_event``) so N subscribers share one ``owner_key`` /
    ``run_log_seal.backstop`` / ``json.dumps`` pass instead of repeating all
    three N times on the single asyncio event loop (R14-C07-04-b2).
    """

    __slots__ = (
        'event_name',
        'control_id',
        'body',
        'control',
        'keys',
        'is_binary',
        '_suffix_by_protocol',
        '_fallback_by_protocol',
    )

    def __init__(
        self,
        event_name: str,
        body: Optional[Dict[str, Any]],
        *,
        control_id: Optional[str] = None,
        control: Any = None,
        keys: Optional[Tuple[str, ...]] = None,
    ) -> None:
        self.event_name = event_name
        self.control_id = control_id
        self.body = body
        self.control = control
        self.keys = keys
        self.is_binary = event_name == STREAM_EVENT and isinstance(body, dict) and 'data' in body
        self._suffix_by_protocol: Dict[int, Optional[str]] = {}
        self._fallback_by_protocol: Dict[int, Dict[str, Any]] = {}

    @classmethod
    def for_task(cls, control: Any, event: Optional[Dict[str, Any]]) -> 'PreparedBroadcastEvent':
        """Precompute monitor keys and bind ``control`` once for a task-event broadcast."""
        evt_name = event.get('event', 'unknown') if isinstance(event, dict) else 'unknown'
        body = event.get('body', None) if isinstance(event, dict) else None
        # The keys _deliver_task_event merges: the run's monitor keys (control_monitor_keys), a pipe key under
        # the run's own key and under the control's (a subscription by token), and the bare '*'
        keys: List[str] = control_monitor_keys(control)
        pipe_id = body.get('pipeId') if isinstance(body, dict) else None
        if pipe_id is not None:
            keys.extend((f'{keys[0]}.{pipe_id}', f'{control_key(control)}.{pipe_id}'))
        keys.append('*')
        return cls(evt_name, body, control_id=control.id, control=control, keys=tuple(keys))

    @classmethod
    def for_server(cls, event: Optional[Dict[str, Any]]) -> 'PreparedBroadcastEvent':
        """Prepare a server-level broadcast event for shared serialization."""
        evt_name = event.get('event', 'unknown') if isinstance(event, dict) else 'unknown'
        body = event.get('body', None) if isinstance(event, dict) else None
        return cls(evt_name, body, control_id='', control=None, keys=('*',))

    def matches_monitors(self, monitors: Dict[str, EVENT_TYPE], event_type: EVENT_TYPE) -> bool:
        """True if any precomputed subscription key in ``monitors`` admits ``event_type``."""
        if not monitors or not self.keys:
            return False
        for k in self.keys:
            pref = monitors.get(k)
            if pref and (event_type & pref):
                return True
        return False

    def render(
        self,
        protocol: int,
        seq: int,
        *,
        encode_wire: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> str:
        """Render the wire JSON text for ``protocol`` and per-connection ``seq``."""
        if protocol not in self._suffix_by_protocol:
            msg: Dict[str, Any] = {'type': 'event', 'seq': 0, 'event': self.event_name}
            if self.body is not None:
                body_copy = dict(self.body) if isinstance(self.body, dict) else self.body
                msg['body'] = body_copy
            if self.control_id is not None:
                body_dict = msg.get('body')
                if isinstance(body_dict, dict):
                    body_dict['__id'] = self.control_id
                elif body_dict is None:
                    msg['body'] = {'__id': self.control_id}
            msg = run_log_seal.backstop(msg)
            if encode_wire is not None:
                msg = encode_wire(msg)
            serialized = json.dumps(msg)
            if serialized.startswith(_SEQ_PREFIX):
                self._suffix_by_protocol[protocol] = serialized[len(_SEQ_PREFIX) :]
            else:
                self._suffix_by_protocol[protocol] = None
                self._fallback_by_protocol[protocol] = msg

        suffix = self._suffix_by_protocol[protocol]
        if suffix is not None:
            return f'{{"type": "event", "seq": {seq},{suffix}'
        return json.dumps({**self._fallback_by_protocol[protocol], 'seq': seq})


class MonitorCommands(DAPConn):
    """
    DAP-based event monitoring and subscription manager for task events.

    This class handles event subscriptions from DAP clients and manages the
    real-time distribution of task-related events. It maintains a registry
    of active monitors and their subscription preferences, ensuring that
    events are routed only to authorized and interested clients.

    Key Features:
    - Multi-client event subscription management
    - Selective event filtering based on subscription type
    - Access control using apikey-based authentication
    - Real-time event forwarding with DAP protocol compliance
    - Dynamic subscription management (subscribe/unsubscribe)

    Attributes:
        _monitors: Dictionary mapping "apikey:token" to EVENT_TYPE subscriptions
                  Controls which events each client receives for specific tasks
        _server: Reference to TaskServer for task access and status queries
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """
        Initialize a new MonitorCommands instance for event subscription management.

        Sets up the monitoring system with an empty subscription registry
        and establishes connection to the task management server.

        Args:
            connection_id (int): Unique identifier for this monitoring connection
            server (TaskServer): The server managing task instances and lifecycle
            transport (TransportBase): Communication transport layer for DAP messages
            **kwargs: Additional arguments passed to parent DAPConn constructor
        """
        # Initialize the monitor subscription registry
        # Format: "apikey:token" -> EVENT_TYPE mapping
        self._monitors: Dict[str, EVENT_TYPE] = {}
        # Per-key monotonic counter bumped ONLY on explicit on_rrext_monitor
        # mutations (never by _forget_control), so queued lifecycle deliveries
        # can distinguish automatic control cleanup from explicit unsubscribe/re-mask.
        self._monitor_revisions: Dict[str, int] = {}
        # Per-key monotonic counter bumped when TASK is enabled, removed, or
        # unsubscribed (never when an update retains TASK), so a queued running
        # snapshot survives a merged subscription update that keeps TASK while
        # still being suppressed if TASK was disabled or unsubscribed.
        self._monitor_task_revisions: Dict[str, int] = {}

        # Held while this connection is sent its task-channel snapshot
        # (``running``) or one task-lifecycle event (begin, end, restart), so
        # the two reach it in one order (R222): a snapshot built after an end
        # went out here never lists that run, and an event sent meanwhile
        # follows the snapshot and is admitted by the session it meets then.
        # Taken inside a control's lifecycle lock, never around one, so the
        # two locks cannot wait on each other
        self._task_order = asyncio.Lock()

    async def send_server_event(
        self,
        event_type: EVENT_TYPE,
        event: Dict[str, Any],
        user_id: str = None,
        org_id: str = None,
        *,
        prepared: Optional[PreparedBroadcastEvent] = None,
        operator: bool = False,
    ) -> None:
        """
        Send a server-level event if this connection is subscribed via the '*' wildcard.

        Filtering order (each check short-circuits if it fails):
        1. Connection must have '*' in its monitor subscriptions
        2. Connection must not be authenticated with an endpoints-scoped key
        3. The event_type bitmask must match the subscription
        4. If org_id is specified, connection's primary org must match
        5. If user_id is specified, connection's userId must match

        Args:
            event_type: Event type bitmask (e.g. EVENT_TYPE.DASHBOARD, EVENT_TYPE.BILLING).
            event: DAP event payload with 'event' and 'body' keys.
            user_id: Optional user scope -- only deliver to this user.
            org_id: Optional org scope -- only deliver to connections in this org.
            operator: The event is about the platform, not about one user's
                account or runs (a failed sign-in): only an operator receives it.
        """
        # Step 1: must be subscribed to wildcard
        if '*' not in self._monitors:
            return
        # Step 2: an endpoints-scoped key receives no server events. They
        # describe the owner's account and the server (connections and their
        # subscriptions, failed sign-ins, deployments, billing), not runs, so
        # the scope cannot filter them; the key carries the owner's userId and
        # org and would pass steps 4 and 5. Its '*' subscription still gets
        # task events, which send_task_event filters by the scope.
        if getattr(getattr(self, '_account_info', None), 'endpoints', None) is not None:
            return
        # Step 3: bitmask must match
        if not (event_type & self._monitors['*']):
            return
        # Step 3b: OPS is every shared engine's internals and MODEL the
        # model server every tenant's models run on, an operator's alone;
        # DASHBOARD needs task.monitor, and an event of it that is about
        # the platform is an operator's too. All are masked at
        # DELIVERY (plan 7.5, B31): a permission that lapsed mid-session
        # stops them at once, whatever the retained subscription says
        if (event_type & PLATFORM_WIDE_TYPES or operator) and not self._is_platform_operator():
            return
        if event_type & EVENT_TYPE.DASHBOARD and not self._dashboard_admitted():
            return
        # Step 4: org scoping
        if org_id is not None:
            info = getattr(self, '_account_info', None)
            if not info:
                return
            conn_org = ''
            if hasattr(info, 'organization') and info.organization:
                org = info.organization
                conn_org = org.get('id', '') if isinstance(org, dict) else getattr(org, 'id', '')
            if conn_org != org_id:
                return
        # Step 5: user scoping
        if user_id is not None:
            info = getattr(self, '_account_info', None)
            if not info or info.userId != user_id:
                return
        if prepared is not None and not prepared.is_binary and hasattr(self, 'send_prepared_event'):
            await self.send_prepared_event(prepared)
        else:
            await self.send_event(event.get('event', 'unknown'), body=event.get('body'))

    def _is_platform_operator(self) -> bool:
        """
        Whether this connection may see what is platform-wide: ``OPS`` and ``MODEL``, and the operator's part of ``DASHBOARD``.

        Returns:
            True for ``sys.admin`` or the server's own ``internal`` identity.
        """
        perms = getattr(getattr(self, '_account_info', None), 'sysPermissions', None) or []
        return 'sys.admin' in perms or 'internal' in perms

    def _on_standalone_server(self) -> bool:
        """
        Whether this session is the one person of a standalone (single-tenant) server.

        Read from the session's own ``capabilities``, which the account
        edition sets when it builds the session: the standalone edition tags
        every session ``'oss'``, a multi-tenant edition never does. Nothing
        of the environment and nothing the client sends is read.

        Returns:
            True when ``'oss'`` is among the session's capabilities.
        """
        return 'oss' in (getattr(getattr(self, '_account_info', None), 'capabilities', None) or ())

    def _dashboard_admitted(self) -> bool:
        """
        Whether this connection may receive the ``DASHBOARD`` stream: an operator, or a credential with ``task.monitor``.

        The stream then carries only what the connection may see: the events
        of its own user (each broadcast names one), and in the engine map the
        runs ``run_view`` shows it (``engine_map_scope``). A key scoped to
        endpoints receives no server event at all (``send_server_event``).

        Returns:
            True when the stream is the connection's to receive.
        """
        if self._is_platform_operator():
            return True
        try:
            self.verify_permission('task.monitor')
            return True
        except PermissionError:
            return False

    def engine_map_scope(self, controls: List['TaskControl']) -> Optional[Tuple[Optional[Set[str]], bool]]:
        """
        What this connection sees of the engine map right now (``engine_map.EngineMapFeed``).

        Args:
            controls: The server's controls.

        Returns:
            None when the connection may not receive the map. Otherwise
            ``(visible, figures)``: for an operator every control (``visible``
            is None) and the shared engines' process figures; for anyone else
            the registry keys of the runs ``run_view`` shows them and their
            credential admits, and no shared engine's figures. The one
            exception is a standalone server: it has one person, every task
            on a shared engine there is theirs and the machine is their own,
            so they are sent the figures too. What they see is unchanged.
        """
        if getattr(getattr(self, '_account_info', None), 'endpoints', None) is not None:
            return None
        if not self._dashboard_admitted():
            return None
        if self._is_platform_operator():
            return None, True
        return {control.key for control in controls if self._may_monitor(control)}, self._on_standalone_server()

    async def send_task_event(
        self,
        event_type: EVENT_TYPE,
        key: str,
        event: Dict[str, Any] = None,
        direct: bool = False,
        *,
        prepared: Optional[PreparedBroadcastEvent] = None,
    ) -> None:
        """
        Forward a task event to this connection when its session admits it (``_deliver_task_event``).

        A task-lifecycle event is admitted and sent in this connection's
        lifecycle order (``_task_order``, R222): the session, permissions,
        endpoint scope and subscription that admit it are read once the order
        is held, with no await before the send, so an identity change while
        it waited behind a snapshot is judged, never an earlier session's
        answer. Every other event is delivered at once.

        Args:
            event_type (EVENT_TYPE): The type/category of the event being forwarded
            key (str): The originating control's registry key
            event (Dict[str, Any]): The event payload (``event`` and ``body``)
            direct (bool): This connection OPENED the event's binding (plan 7.5)
            prepared (PreparedBroadcastEvent, optional): Shared precomputed keys
                and lazily serialized frame cache for this broadcast.
        """
        if event_type & EVENT_TYPE.TASK:
            async with self._task_order:
                await self._deliver_task_event(event_type, key, event, direct, prepared=prepared)
        else:
            await self._deliver_task_event(event_type, key, event, direct, prepared=prepared)

    def _capture_control_monitor_revs(
        self, control: Any, event_type: EVENT_TYPE, event: Optional[Dict[str, Any]] = None
    ) -> Dict[str, int]:
        """Snapshot exact control subscription keys (and their explicit-change revisions) that ``_forget_control`` strips."""
        if not self._monitors:
            return {}
        revs = getattr(self, '_monitor_revisions', None)
        if not isinstance(revs, dict):
            revs = {}
        captured: Dict[str, int] = {}
        project_key = owner_key(
            control.run_kind, control.owner_id, control.project_id, control.source, control.pinned_version
        )
        pipe_id = (event or {}).get('body', {}).get('pipeId')
        # _forget_control strips the project key and the control's own key (a subscription by token)
        for own_key in (project_key, control_key(control)):
            names = (own_key,) if pipe_id is None else (f'{own_key}.{pipe_id}', own_key)
            for name in names:
                pref = self._monitors.get(name)
                if pref is not None and bool(pref & event_type):
                    captured[name] = revs.get(name, 0)
        return captured

    def _matches_control_monitor(
        self, control: Any, event_type: EVENT_TYPE, event: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Whether this connection holds an exact control subscription that ``_forget_control`` strips."""
        return bool(self._capture_control_monitor_revs(control, event_type, event))

    def _allow_forgotten_sub_delivery(
        self, allow_forgotten_sub: bool, forgotten_sub_revs: Optional[Dict[str, int]]
    ) -> bool:
        """Whether a queued lifecycle event may still be delivered after ``_forget_control`` stripped its exact key."""
        if forgotten_sub_revs:
            revs = getattr(self, '_monitor_revisions', None)
            if not isinstance(revs, dict):
                revs = {}
            return any(mk not in self._monitors and revs.get(mk, 0) == rev for mk, rev in forgotten_sub_revs.items())
        return allow_forgotten_sub

    async def _send_task_event_for_control(
        self,
        event_type: EVENT_TYPE,
        key: str,
        control: Any,
        event: Dict[str, Any] = None,
        direct: bool = False,
        allow_forgotten_sub: bool = False,
        forgotten_sub_revs: Optional[Dict[str, int]] = None,
        *,
        prepared: Optional[PreparedBroadcastEvent] = None,
    ) -> None:
        """Deliver a queued task event using a captured ``control`` while re-checking live session permissions."""
        if event_type & EVENT_TYPE.TASK:
            async with self._task_order:
                await self._deliver_task_event(
                    event_type,
                    key,
                    event,
                    direct,
                    control=control,
                    allow_forgotten_sub=allow_forgotten_sub,
                    forgotten_sub_revs=forgotten_sub_revs,
                    prepared=prepared,
                )
        else:
            await self._deliver_task_event(
                event_type,
                key,
                event,
                direct,
                control=control,
                allow_forgotten_sub=allow_forgotten_sub,
                forgotten_sub_revs=forgotten_sub_revs,
                prepared=prepared,
            )

    async def _deliver_task_event(
        self,
        event_type: EVENT_TYPE,
        key: str,
        event: Dict[str, Any] = None,
        direct: bool = False,
        control: Any = None,
        allow_forgotten_sub: bool = False,
        forgotten_sub_revs: Optional[Dict[str, int]] = None,
        *,
        prepared: Optional[PreparedBroadcastEvent] = None,
    ) -> None:
        """
        Forward a task event to subscribed monitors based on their subscription preferences.

        Nothing here awaits before the send, so the checks below are the
        session's answer when the event leaves (``send_task_event`` holds the
        lifecycle order for a lifecycle event).

        This method implements the core event routing logic, checking if any
        monitors are subscribed to events for the specified task and whether
        the event type matches their subscription level.

        Args:
            type (EVENT_TYPE): The type/category of the event being forwarded
            id (str): Unique identifier for the specific task instance
            key (str): The originating control's registry key
            event (Dict[str, Any]): The event payload containing:
                - event: String identifier for the event type
                - body: Event-specific data payload
            direct (bool): This connection OPENED the event's binding (plan
                7.5, opener first): the event is delivered without a
                subscription, once the permission checks pass.

        Event Routing Logic:
        - Events are only sent to monitors subscribed to the run's owner-scoped key
        - No forwarding occurs if no monitors are subscribed to the task
        """

        async def _send_event(pref: EVENT_TYPE) -> None:
            """
            Conditionally forward a single event to this connection.

            Checks whether the event_type bits are set in the caller's subscription
            preference (pref). If so, extracts the event name and body from the outer
            event dict and sends it over the DAP transport using the task's short id.

            Args:
                pref (EVENT_TYPE): The merged subscription bitmask for this connection.
                    The event is only forwarded when (event_type & pref) is non-zero.
            """
            # If this is not being listened for, skip the forwarding
            if not (event_type & pref):
                return

            # Extract event details for DAP-compliant forwarding
            evt_name = event.get('event', 'unknown')
            body = event.get('body', None)

            # Send the event to the subscribed client using plain DAP. The
            # continuum stamps (eventTime + logSeq) ride INSIDE the shared
            # body, stamped once by the task — every monitor sees the SAME
            # stamps the run log recorded, and the DAP envelope stays pure
            # protocol (each connection mints its own header seq).
            if prepared is not None and not prepared.is_binary and hasattr(self, 'send_prepared_event'):
                await self.send_prepared_event(prepared)
            else:
                await self.send_event(evt_name, id=control.id, body=body)

        # A queued lifecycle event whose control left the registry before dequeue carries the captured control,
        # and may reach a subscription _forget_control stripped meanwhile (_allow_forgotten_sub_delivery below):
        # the fast-path and the registry check are skipped for it
        forgotten_ok = control is not None and (allow_forgotten_sub or bool(forgotten_sub_revs))

        # Fast-path before control lookup, permission checks, and key derivation:
        # a non-direct connection with no matching monitor subscription drops the event quickly.
        # When prepared keys are available, check them directly instead of scanning all subscriptions.
        if not direct and not forgotten_ok:
            if not self._monitors:
                return
            if prepared is not None and prepared.keys is not None:
                if not prepared.matches_monitors(self._monitors, event_type):
                    return
            else:
                event_mask = getattr(event_type, 'value', event_type)
                if not any(getattr(pref, 'value', pref) & event_mask for pref in self._monitors.values()):
                    return

        # Get the task by its registry key (or use the captured control for a queued lifecycle event). A control
        # looked up here is verified live: if prepared carried a snapshot of a control that was since removed or
        # replaced under key, delivery is refused
        if control is None:
            control = self._server.control_by_key(key)
            if prepared is not None and prepared.control is not None and control is not prepared.control:
                return

        # Whether this person sees the run at all is THE one rule (run_view):
        # the caller their own run in full, the team view (team.admin or
        # task.monitor on the run's team) that team's runs, an org admin every
        # run of the org; nobody else receives another caller's events.
        view = run_view(self._account_info, control)
        if view is None:
            return

        # The credential keeps to its own scope (_credential_admits): its own
        # run reaches a key holding task.monitor or task.data (a data key that
        # opened its own run receives that run's events); another's run needs
        # what grants its view (task.monitor or team.admin), its SSE task.data, and SSE, a run's data, also needs
        # task.data on the run, as before. A key with an endpoints scope
        # receives only the runs inside it.
        if view == RUN_VIEW_OWN:
            if not self._credential_admits(view):
                return
        else:
            if event_type == EVENT_TYPE.SSE:
                self.verify_permission('task.data')
            elif not self._credential_admits(view):
                raise PermissionError("Permission 'task.monitor' denied")
            if event_type == EVENT_TYPE.SSE and 'task.data' not in resolve_run_permissions(self._account_info, control):
                return
        if not in_endpoint_scope(getattr(self._account_info, 'endpoints', None), control.address):
            return

        # The opener needs no subscription: the binding is its own request
        if direct:
            await _send_event(event_type)
            return

        # Precomputed keys already verified a matching monitor above (not for a forgotten subscription's event,
        # which skipped that check and is judged below)
        if prepared is not None and prepared.keys is not None and not forgotten_ok:
            await _send_event(event_type)
            return

        # The owner-scoped keys the run's events reach (control_monitor_keys):
        # events land on the key of the run's OWNER (team for @team deploys,
        # user for a sent pipeline and @me), so a sent run, an @me deploy, and a @team
        # deploy of the same pipeline never alias in the keyspace. Every
        # match below, '*' included, carries only a run this connection sees
        # (run_view above).
        keys = control_monitor_keys(control)
        project_key = keys[0]

        # Gather all matching subscription keys and merge their preferences
        # so each subscriber receives the event at most once.
        merged_preference = EVENT_TYPE(0)

        # Pipe-scoped check (most specific) — SSE carries the slot as `pipeId`,
        # FLOW (`apaevt_flow`) carries it as `id` (under the run's own key, or
        # under the control's for a subscription by token)
        body = event.get('body') if isinstance(event, dict) else None
        if isinstance(body, dict):
            pipe_id = body.get('pipeId')
            if pipe_id is None and event_type == EVENT_TYPE.FLOW:
                pipe_id = body.get('id')
            if pipe_id is not None:
                for pipe_key in (f'{project_key}.{pipe_id}', f'{control_key(control)}.{pipe_id}'):
                    if pipe_key in self._monitors:
                        merged_preference |= self._monitors[pipe_key]

        # The run's own key, its owner's project wildcard, for a pinned run
        # the all-sources key of its version, and the control's own key
        for monitor_key in keys:
            if monitor_key in self._monitors:
                merged_preference |= self._monitors[monitor_key]

        # Global wildcard check (all tasks)
        if '*' in self._monitors:
            merged_preference |= self._monitors['*']

        # Send once with the merged preference (a lifecycle event in this
        # connection's order, held by send_task_event, R222). If remove_task's
        # _forget_control already stripped the exact subscription key while a
        # lifecycle event waited in the slow-subscriber queue, allow delivery
        # only when the caller did not explicitly change or remove that key
        # since enqueue (live visibility/permissions above passed).
        if merged_preference & event_type:
            await _send_event(merged_preference)
        elif self._server._task_control.get(key) is not control and self._allow_forgotten_sub_delivery(
            allow_forgotten_sub, forgotten_sub_revs
        ):
            await _send_event(event_type)

        return

    def watches(self, control: 'TaskControl') -> bool:
        """
        Whether this connection holds a subscription that names ``control``.

        A subscription names the run when its key is one the run's events
        reach (:func:`control_monitor_keys`: the run's own key, its owner's
        project wildcard, the all-sources key of its pinned version, the
        control's own key a subscription by token holds) or a pipe key under
        the run's own key or the control's. The bare ``'*'`` subscription
        names no run. Whose connection this is is the caller's question
        (``TaskServer._watched``).

        Args:
            control: The run.

        Returns:
            True when a subscription of this connection names the run.
        """
        keys = control_monitor_keys(control)
        prefixes = (f'{keys[0]}.', f'{control_key(control)}.')
        return any(key in keys or key.startswith(prefixes) for key in self._monitors)

    def _credential_admits(self, view: Optional[str]) -> bool:
        """
        Whether this connection's credential reaches a run seen in ``view``: its own scope, beside ``run_view``.

        A person's own run reaches a credential holding ``task.monitor`` or
        ``task.data`` (a data key that opened its own run receives that run's
        events); a run seen through the team or org view needs what grants
        that view, ``task.monitor`` or ``team.admin``. ``verify_permission`` is the union over the
        person's teams, so it never decides WHICH runs are seen, only what
        the key may carry.

        Args:
            view: The run's view (``run_view``); None, for no run named,
                asks whether the credential could reach any run (its own).

        Returns:
            bool: True when the credential admits the view.
        """
        wanted = ('task.monitor', 'team.admin') if view not in (None, RUN_VIEW_OWN) else ('task.monitor', 'task.data')
        for perm in wanted:
            try:
                self.verify_permission(perm)
                return True
            except PermissionError:
                continue
        return False

    def _may_monitor(self, control: 'TaskControl | None' = None) -> bool:
        """
        Return True when this connection sees the named run and its credential admits that view.

        Catch-up events carry the same payloads as the live SUMMARY and TASK
        events, so they are held to the rule ``send_task_event`` applies to
        those types: the person sees the run (``run_view``: their own, their
        team view's, their org's as its admin) and the credential admits that
        view (``_credential_admits``). A credential that does not is skipped
        quietly, the way ``broadcast_task_event`` skips it for live events:
        the subscription still stands.

        Args:
            control: The run the catch-up describes; None asks whether the
                credential could reach any run (each row of the running
                snapshot is then judged on its own).

        Returns:
            bool: True if the connection may receive monitor events (of that run).
        """
        if control is None:
            return self._credential_admits(None)
        view = run_view(self._account_info, control)
        return view is not None and self._credential_admits(view)

    async def _send_updates(
        self,
        control: 'TaskControl | None',
        prev: EVENT_TYPE,
        curr: EVENT_TYPE,
        project_id: str = None,
        source: str = None,
        epoch: Optional[int] = None,
        monitor_key: Optional[str] = None,
        monitor_task_rev: Optional[int] = None,
        wildcard: bool = False,
    ) -> None:
        """
        Send immediate catch-up events for newly enabled subscription bits.

        When a client subscribes to new event types (i.e. bits that were not
        previously set), this method sends the current state for those types
        so the client does not have to wait for the next natural event. This
        keeps clients in sync with the task even if they connect mid-run.

        Currently handled catch-up types:
        - SUMMARY: If the task is running, sends its current status snapshot.
          If the task is not running, sends an empty TASK_STATE.NONE status
          so the client can display a "not running" indicator.
        - TASK: Sends the list of all currently active tasks owned by this user,
          so the client knows which tasks are already in-progress.
        - DASHBOARD, on the wildcard: sends the engine map (every task the
          caller sees, the engine each points to, the IGlobal sets) and has
          the feed send what changes from then on (``engine_map``).
        - A type served from outside the task server (MODEL): its registered
          listener is told, and sends its own (``register_subscription_listener``).

        The running-task snapshot and the active task list are sent only to a
        connection that holds ``task.monitor``, the permission the live
        SUMMARY and TASK events require (see ``send_task_event``). The empty
        "not running" state is not gated: it echoes back only the project and
        source the caller supplied.

        Args:
            control (TaskControl | None): The task control for the subscription,
                or None if the task is not currently running.
            prev (EVENT_TYPE): The bitmask of event types that were subscribed
                before this call (used to compute which bits are newly set).
            curr (EVENT_TYPE): The new bitmask of event types after the update.
            project_id (str, optional): Project identifier used to build an empty
                status payload when control is None.
            source (str, optional): Source component identifier used alongside
                project_id when control is None.
            epoch (int, optional): The ``_session_epoch`` of the session that
                set the subscription (``set_monitor``'s snapshot, R314). Each
                catch-up is sent only while it is still the connection's
                session, the TASK snapshot checked again once the lifecycle
                lock's wait is behind; otherwise ``SessionChanged`` is raised
                (never swallowed) and nothing more is sent. None checks
                nothing.
            wildcard (bool): The subscription is the wildcard's ('*'), the
                only one the DASHBOARD stream is delivered through.

        Raises:
            SessionChanged: ``epoch`` moved before a catch-up was sent.
        """

        def still_the_session() -> None:
            """Refuse once the session that set the subscription was replaced (R314)."""
            if epoch is not None:
                require_session(self, epoch, MONITOR_SESSION_CHANGED)

        # Figure out what was just turned on
        new = curr & ~prev  # Bits that are in curr but NOT in prev

        # If we just turned on summary
        if new & EVENT_TYPE.SUMMARY:
            still_the_session()
            try:
                if control:
                    # Task is running: send current status, under the same
                    # permission as a live status update
                    if self._may_monitor(control):
                        # The same view polled status and task lists read (handles moved controls), with the
                        # identity every task event body carries: a client tells a publication's run from a
                        # sent one by it, as it does on the live status
                        # Deferred: the server module imports this one
                        from ..task_server import TaskServer

                        status = control.status_view()
                        status.update(TaskServer._control_identity(control))
                        await self.send_event(
                            event='apaevt_status_update',
                            id=control.id,
                            body=status,
                        )
                elif project_id is not None and source is not None:
                    # Task is not running: send empty state so client shows "not running"
                    empty_status = TASK_STATUS(
                        state=TASK_STATE.NONE.value,
                        project_id=project_id,
                        source=source,
                        status='Not running',
                    )
                    await self.send_event(
                        event='apaevt_status_update',
                        id=f'{project_id}.{source}',
                        body=empty_status.model_dump(),
                    )
            except Exception:
                pass

        # If we just turned on task (same permission as a live task event).
        # The snapshot is built and sent in this connection's lifecycle order
        # (R222): an end that reached it first leaves that run out (its
        # control is told ended, run_ended), and a begin or end sent while it
        # is built follows it
        if new & EVENT_TYPE.TASK:
            # The summary's send awaited: the session that set the
            # subscription is checked before its permission is read
            still_the_session()
        if new & EVENT_TYPE.TASK and self._may_monitor():
            from ..task_server import CONST_EVENT_SEND_TIMEOUT

            def _snapshot_still_subscribed() -> bool:
                """Verify TASK remained continuously enabled on the subscription that queued this catch-up."""
                if monitor_key is None:
                    return True
                task_revs = getattr(self, '_monitor_task_revisions', None)
                if (
                    monitor_task_rev is not None
                    and isinstance(task_revs, dict)
                    and task_revs.get(monitor_key) != monitor_task_rev
                ):
                    return False
                return bool(self._monitors.get(monitor_key, EVENT_TYPE.NONE) & EVENT_TYPE.TASK)

            async def _deliver_snapshot() -> None:
                async with self._task_order:
                    # A re-authentication while this waited judges it again:
                    # the snapshot goes only to the session that set the
                    # subscription (R314: a replaced one is refused, its
                    # subscription already cleared), and only if it may monitor
                    # and the originating subscription still includes TASK.
                    still_the_session()
                    if self._may_monitor() and _snapshot_still_subscribed():
                        await asyncio.wait_for(self._send_running_snapshot(), CONST_EVENT_SEND_TIMEOUT)

            try:
                # If this connection already has an active delivery drainer (e.g.
                # queued events ahead of this subscribe), queue the snapshot on the
                # same FIFO drainer so R222 lifecycle ordering is preserved.
                conn_id = getattr(self, '_connection_id', None)
                queues = getattr(self._server, '_conn_delivery_queues', None)
                active_state = queues.get(conn_id) if isinstance(queues, dict) and conn_id is not None else None
                if (
                    active_state is not None
                    and active_state.task is not None
                    and not active_state.task.done()
                    and callable(getattr(self._server, '_enqueue_delivery', None))
                ):
                    self._server._enqueue_delivery(
                        conn_id,
                        self,
                        what="task event 'apaevt_task' (running snapshot)",
                        deliver=_deliver_snapshot,
                        is_lifecycle=True,
                        error_prefix='Failed to send running snapshot to connection',
                    )
                else:
                    await _deliver_snapshot()
            except SessionChanged:
                raise
            except Exception:
                pass

        # A dashboard subscription on the wildcard is answered with the whole
        # engine map, so the monitor draws from this one event, and the feed
        # then sends it what changes. EVERY such subscription is answered, not
        # only the first: asking again is how a client gets a new snapshot (an
        # update it lost, a second view sharing the connection's one
        # subscription). A subscription to one run that names every type
        # ('all') carries the bit too, and is sent no map. Neither is a key
        # scoped to endpoints: it receives no server event (``engine_map_scope``),
        # and its scope cannot change within the session, so the feed would
        # keep a viewer it never sends to
        endpoint_scoped = getattr(getattr(self, '_account_info', None), 'endpoints', None) is not None
        if wildcard and curr & EVENT_TYPE.DASHBOARD and not endpoint_scoped:
            still_the_session()
            try:
                await feed_of(self._server).attach(self)
            except Exception as e:
                self.debug_message(f'Failed to send the engine map: {e}')

        # What serves a type from outside the task server sends its own
        # catch-up (register_subscription_listener), to this session only
        for listened, listener in list(_SUBSCRIPTION_LISTENERS):
            if not (new & listened):
                continue
            still_the_session()
            try:
                await listener(self)
            except SessionChanged:
                raise
            except Exception:
                pass

        # And done
        return

    async def _send_running_snapshot(self) -> None:
        """
        Send this connection the task channel's ``running`` snapshot: every active run it may monitor.

        The caller holds this connection's lifecycle order (``_task_order``),
        so no begin or end reaches it while the snapshot is built and sent. A
        run whose end already went out (``TaskControl.run_ended``) is not
        listed, whatever its status still reads.
        """
        # Loop through all active tasks the caller has access to
        tasks: List[Dict[str, Any]] = []
        endpoints = getattr(self._account_info, 'endpoints', None)
        for token, target in self._server._task_control.items():
            # Skip runs the caller does not see (run_view: their own, the
            # team view's, an org admin's; a scoped key sees only the runs
            # inside its endpoints)
            if not self._may_monitor(target):
                continue
            if not in_endpoint_scope(endpoints, target.address):
                continue

            # A run whose end already went out is over for every listener
            if target.run_ended:
                continue

            # Get the task status once
            status = target.status_view()

            # Only include tasks that are "active" (not idle, not completed)
            # Active states: STARTING(1), INITIALIZING(2), RUNNING(3), STOPPING(4)
            # Exclude: NONE(0), COMPLETED(5), CANCELLED(6)
            if status.get('state') in [
                TASK_STATE.STARTING.value,
                TASK_STATE.INITIALIZING.value,
                TASK_STATE.RUNNING.value,
                TASK_STATE.STOPPING.value,
            ]:
                tasks.append(
                    {
                        'id': target.id,
                        'name': status.get('name'),
                        'projectId': target.project_id,
                        'source': target.source,
                        # Identity stamps (parity with the per-event
                        # _forward_task_event stamp): clients attribute
                        # deploy runs to DEPLOYMENTS, never ad-hoc.
                        # Read from the CONTROL — the previous getattr
                        # fallbacks targeted fields that never existed
                        # on TaskControl, so every row reported a dev
                        # run with no team.
                        'runKind': target.run_kind,
                        'teamId': target.teamId if target.run_kind == 'deploy' else '',
                        # Where the run lives (plan 7.5): the owner a
                        # log reader passes back unchanged, then the
                        # full address, rung and version every task
                        # event carries (a pinned run, C.36, adds
                        # pinned: True beside its version)
                        'owner': target.owner,
                        **target.run_identity(),
                        # The control's handle, as every begin and end
                        # names it, so a client matches this row to the
                        # events that follow (R60)
                        'controlId': target.control_id,
                    }
                )

        # We use the standard send event since we may not have a control
        await self.send_event(
            event='apaevt_task',
            body={
                'action': 'running',
                'tasks': tasks,
            },
        )

    async def set_monitor(
        self,
        token: str = None,
        project_id: str = None,
        source: str = None,
        pipe_id: int = None,
        type: EVENT_TYPE = EVENT_TYPE.NONE,
        team_id: str = '',
        run_kind: str = '',
        org_id: str = '',
        version: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Configure event monitoring subscription for a specific task.

        Updates the monitor registry to add, modify, or remove event subscriptions
        for a given task. This allows clients to dynamically control which events
        they receive from specific tasks.

        Subscription keys are owner-scoped (see :func:`owner_key`).
        ``team_id`` set addresses the team's deploy run; absent, the
        caller's OWN runs — their sent pipelines' continuum (``dev``) by
        default, or the caller's personal (@me) deploy continuum when
        ``run_kind='deploy'``. A project/source subscription therefore only
        ever receives the caller's own events — a teammate's sent run is
        watchable only via its task token. A subscription by token names the
        control itself (:func:`control_key`), whatever identity it has then.

        Args:
            token (str): Unique identifier for the task to monitor
            project_id (str): Project scope (with source, instead of token)
            source (str): Source scope; '*' subscribes all sources
            pipe_id (int): Optional pipe narrowing
            type (EVENT_TYPE): Subscription bits
            team_id (str): Owner team — subscribe to that team's deploy run;
                empty subscribes the caller's own runs
            run_kind (str): Teamless scope selector: '' / 'dev' = the
                caller's sent pipelines; 'deploy' = the caller's personal @me
                deploy runs. Ignored when team_id is set (a team scope is
                always the deploy continuum).
            org_id (str): The active org — subscribe to the org's deploy
                runs (@org, an unattended @public), its admins only.

        Returns:
            Dict[str, Any]: Status information about the subscription change

        Side Effects:
        - Updates internal _monitors registry
        - Logs subscription changes for debugging purposes
        - NONE type removes the subscription entirely from registry
        """
        control = None

        # ONE snapshot of the session, with no await before it (R314): the
        # permission checks, the subscription key's owner and the resolution
        # are this session's. A second `auth` replaces _account_info, bumps
        # _session_epoch and clears _monitors (TaskConn._end_session), so a
        # subscription resolved for this session is refused once the session
        # moved, before it is registered: never one session's key (its runs'
        # events) on a connection that is the next one's
        info = self._account_info
        epoch = getattr(self, '_session_epoch', 0)
        session_changed = MONITOR_SESSION_CHANGED

        # OPS is engine-level and reachable only through the wildcard, by an
        # operator (plan 7.5): a control-scoped subscription never carries it.
        # MODEL is the model server's, no run's, and is held to the same rule
        if token != '*' and type & WILDCARD_ONLY_TYPES:
            refused = 'OPS' if type & EVENT_TYPE.OPS else 'MODEL'
            raise PermissionError(f'{refused} is subscribed on the wildcard, by sys.admin')

        # If we are supposed to monitor all tasks...
        if token == '*':
            # Only token can be specified
            if project_id or source:
                raise ValueError('You must specifiy either token or project_id/source, not both')
            # OPS and MODEL on the wildcard are an operator's (plan 7.5): every
            # shared engine's internals, and the model server every tenant's
            # models run on. DASHBOARD needs task.monitor: it carries the
            # caller's own account events and the runs they see
            if type & PLATFORM_WIDE_TYPES and not self._is_platform_operator():
                raise PermissionError('OPS and MODEL subscriptions require sys.admin')
            if type & EVENT_TYPE.DASHBOARD and not self._dashboard_admitted():
                raise PermissionError(
                    'DASHBOARD subscriptions require task.monitor '
                    '(ALL includes DASHBOARD; name individual event types instead, '
                    'e.g. TASK, SUMMARY, FLOW, OUTPUT, SSE)'
                )

            event_key = '*'
            event_id = None
            filter_name = '<all>'

        # If a token is specified, resolve it to project_id/source
        elif token:
            # Only token can be specified
            if project_id or source:
                raise ValueError('You must specifiy either token or project_id/source, not both')

            # The control id the client was handed, or an address (bare or
            # rooted) resolved under the caller's account through THE
            # resolver, registered controls only (plan 3.2, 7.5; run-scoped
            # either way: task.monitor there asks run_view, so a run is
            # subscribable by whoever sees it, and delivery filters each
            # event by the same rule)
            resolution = await self._server.resolve_target(info, token, 'task.monitor', mode=RESOLVE_ATTACH)
            control = resolution.control

            # The key names the resolved CONTROL, however the token addressed
            # it: the control keeps it when it takes another identity in
            # place, and delivery judges each event on the run as it is then
            event_key = control_key(control)
            event_id = control.id
            filter_name = control.id

        # If project/source we specified
        elif project_id and source:
            # A team-scoped (deploy-run) subscription requires task.monitor on
            # THAT team, checked HERE. Subscribe-before-launch must not register
            # under a foreign team's key: the resolver below only fires when a
            # run is LIVE; for a not-running foreign scope it raises, which the
            # except-Exception swallow would let through, leaving the
            # subscription registered under the foreign key. (OSS-safe: the
            # synthetic 'local' team grants monitor.)
            if team_id and 'task.monitor' not in resolve_task_permissions(info, team_id):
                raise PermissionError('Access denied: no permissions for this team')
            # The org's runs are watched by its admins (plan 8.3), in the active org only
            organization = getattr(info, 'organization', None) or {}
            if org_id and (str(organization.get('id') or '') != org_id or not resolve_org_permissions(info)):
                raise PermissionError("Access denied: the org's runs are watched by its admins")

            # run_kind, when supplied, must name a real continuum — but ONLY on
            # the teamless path. A team scope is always the deploy continuum
            # (teamId wins below), so run_kind is ignored there and must not
            # reject an otherwise valid team subscription. On the teamless path
            # a bogus run_kind would key under a 'p.<garbage>.' slot no run ever
            # matches, and invalid casing ('Deploy', 'DEV') silently forks a
            # dead subscription instead of aliasing the intended one. Absent =
            # the caller's dev continuum.
            if not team_id and run_kind and run_kind not in ('dev', 'deploy'):
                raise ValueError(f"invalid runKind {run_kind!r} — expected 'dev' or 'deploy'")

            # Resolve the requested scope's owner: the named team's deploy
            # run, or (no team) the CALLER's own runs — dev by default, or
            # the caller's personal @me deploy when runKind says so. teamId
            # WINS over runKind (a team scope is always the deploy
            # continuum) so an existing team subscription can never be
            # accidentally re-keyed into the dev continuum. The key is
            # derivable without the control so subscribe-before-launch works.
            owner_id = team_id or org_id or info.userId
            key_kind = 'deploy' if (team_id or org_id) else (run_kind or 'dev')
            # A pinned run (a version other than its rung's published one,
            # plan 3.2) publishes under its own key; ``version`` subscribes it
            event_key = owner_key(key_kind, owner_id, project_id, source, version)

            # It is ok if the task doesn't exist at this point in time (a
            # subscription before the launch). When it does, ONE resolver
            # names it (plan 3.2): the caller's developer id, the pipe and the
            # source; a key's endpoints scope is enforced inside it. The
            # address is ROOTED at the owner the key names (=team/<tid>/,
            # =org/<oid>/ or @me/), and on @me the run found must be of the
            # kind the key names, so a dev-keyed subscription never reads a
            # personal deploy's status, nor the reverse; the all-sources
            # scope ('*') is no address at all
            developer_id = _developer_id_of(self)
            address = (
                build_address(developer_id, project_id, source)
                if developer_id and source != ENDPOINT_ANY_SOURCE
                else ''
            )
            if address and version is not None:
                address = f'{address}:{int(version)}'
            try:
                if not address:
                    raise TaskError(TaskError.NOT_REGISTERED, 'no developer id: no live run can exist yet')
                if team_id:
                    target = format_root(KIND_TEAM, team_id, True, address)
                elif org_id:
                    target = format_root(KIND_ORG, org_id, True, address)
                else:
                    target = format_root(KIND_ME, rest=address)
                resolution = await self._server.resolve_target(info, target, 'task.monitor', mode=RESOLVE_ATTACH)
                control = resolution.control
                if control.run_kind != key_kind:
                    raise TaskError(TaskError.NOT_REGISTERED, f'no {key_kind} run of {address!r} is running')

                # The task is running, we can fill it in
                event_id = control.id
                filter_name = control.id

            except PermissionError:
                raise

            except Exception:
                # Nothing of the requested continuum runs: no control rides on (one of another continuum the
                # lookup found included), so the catch-up sends that continuum's empty status
                control = None
                event_id = None
                filter_name = f'<Project:{address or project_id + "." + source}>'

        else:
            # Invalid
            raise ValueError('You must specifiy either token or project_id/source')

        # If a pipe_id is specified, narrow the key to that specific pipe
        if pipe_id is not None and event_key != '*':
            event_key = f'{event_key}.{pipe_id}'
            filter_name = f'{filter_name}.pipe{pipe_id}'

        # The resolver's awaits are behind: a session replaced meanwhile
        # already had its monitors cleared, and this key is the previous
        # session's, so nothing is registered or removed
        require_session(self, epoch, session_changed)

        try:
            revs = getattr(self, '_monitor_revisions', None)
            if not isinstance(revs, dict):
                revs = {}
                self._monitor_revisions = revs
            revs[event_key] = revs.get(event_key, 0) + 1

            task_revs = getattr(self, '_monitor_task_revisions', None)
            if not isinstance(task_revs, dict):
                task_revs = {}
                self._monitor_task_revisions = task_revs
            prev = self._monitors.get(event_key, EVENT_TYPE.NONE)
            had_task = bool(prev & EVENT_TYPE.TASK)
            has_task = bool(type & EVENT_TYPE.TASK)
            if not (had_task and has_task):
                task_revs[event_key] = task_revs.get(event_key, 0) + 1

            if type == EVENT_TYPE.NONE:
                # Unsubscribe: remove from monitor registry
                self._monitors.pop(event_key, None)
                self.debug_message(f'Removed monitoring for "{filter_name}"')

                await self._server.broadcast_server_event(
                    EVENT_TYPE.DASHBOARD,
                    {
                        'event': 'apaevt_dashboard',
                        'body': {
                            'action': 'monitor_changed',
                            'timestamp': time.time(),
                            'connectionId': self.get_connection_id(),
                            'clientName': self._client_info.get('name'),
                            'clientVersion': self._client_info.get('version'),
                            'key': filter_name,
                            'change': 'unsubscribed',
                        },
                    },
                    user_id=info.userId,
                )
            else:
                # Subscribe or update: add/modify registry entry
                self._monitors[event_key] = type
                self.debug_message(f'Set "{filter_name}" monitoring to {type}')

                await self._server.broadcast_server_event(
                    EVENT_TYPE.DASHBOARD,
                    {
                        'event': 'apaevt_dashboard',
                        'body': {
                            'action': 'monitor_changed',
                            'timestamp': time.time(),
                            'connectionId': self.get_connection_id(),
                            'clientName': self._client_info.get('name'),
                            'clientVersion': self._client_info.get('version'),
                            'key': filter_name,
                            'change': 'subscribed',
                        },
                    },
                    user_id=info.userId,
                )

                # Send updates for what was missed (or empty state if task not
                # running), to this session only: one replaced during the
                # broadcast's await had the subscription cleared with it, and
                # is sent nothing of the previous session's run
                require_session(self, epoch, session_changed)
                await self._send_updates(
                    control,
                    prev,
                    type,
                    project_id=project_id,
                    source=source,
                    epoch=epoch,
                    monitor_key=event_key,
                    monitor_task_rev=task_revs.get(event_key, 0),
                    wildcard=event_key == '*',
                )

            # The change is done (a removal stays removed), but its completion
            # (the event id, the success reply) goes only to the session that
            # asked: one replaced during the broadcast or the catch-up is
            # refused (R314)
            require_session(self, epoch, session_changed)

            # Return the event id to put into the response
            return event_id

        except Exception as e:
            # Log subscription management errors
            self.debug_message(f'Error configuring monitoring: {str(e)}')
            raise

    async def on_rrext_monitor(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle DAP 'rrext_monitor' command to establish or modify event subscriptions.

        This is the main entry point for clients to configure their event monitoring
        preferences. It processes the monitoring request, updates subscriptions,
        and optionally sends an immediate status update for active tasks.

        Args:
            request (Dict[str, Any]): DAP monitor request containing:
                - apikey: Authentication key for task access
                - token: Task identifier to monitor
                - arguments: Configuration options including:
                    - listenType: int with EVENT_TYPE bit flags

        Returns:
            Dict[str, Any]: DAP-compliant response acknowledging subscription change

        Workflow:
        1. Extract authentication and task identification from request
        2. Parse subscription preferences from request arguments
        3. Update monitor registry with new subscription settings
        4. Attempt to send immediate status update if task is active
        5. Return confirmation response to client

        Raises:
            TaskPermissionDenied: The caller may not watch what it names: the
                code ``TASK_PERMISSION_DENIED`` rides the error packet, so a
                client stops asking instead of retrying (F67). A session that
                changed meanwhile keeps its own refusal (``SessionChanged``).
            TaskError: ``TASK_INVALID_ARGUMENT`` (``field='team'``) for the
                retired ``team`` option
            Exception: If subscription setup or status update fails
        """
        valid_event_names = ', '.join(sorted(EVENT_TYPE.__members__.keys()))
        all_valid_bits = 0
        for member in EVENT_TYPE.__members__.values():
            all_valid_bits |= member.value

        def strings_to_bitmask(event_strings: List[Any]) -> int:
            """
            Convert an array of event type name strings into a combined integer bitmask.

            Each entry must be a string matching an EVENT_TYPE member name
            (case-insensitive). Unknown names or non-string entries raise
            ``TaskError(TASK_INVALID_ARGUMENT)`` instead of being dropped so a
            typo can never silently narrow or remove a subscription.

            Args:
                event_strings (List[Any]): List of EVENT_TYPE member names, e.g.
                    ['SUMMARY', 'TASK', 'SSE'].

            Returns:
                int: OR-combination of the matching EVENT_TYPE values.
                    Returns 0 for an empty list (explicit unsubscribe).
            """
            bitmask = 0
            for event_str in event_strings:
                if not isinstance(event_str, str):
                    raise TaskError(
                        TaskError.INVALID_ARGUMENT,
                        f'types entries must be EVENT_TYPE names (got {type(event_str).__name__})',
                        field='types',
                    )
                event_type = EVENT_TYPE.__members__.get(event_str.upper())
                if event_type is None:
                    raise TaskError(
                        TaskError.INVALID_ARGUMENT,
                        f"Unknown event type '{event_str}'; valid names are: {valid_event_names}",
                        field='types',
                    )
                bitmask |= event_type.value
            return bitmask

        # Parse monitoring configuration from request arguments
        args = request.get('arguments')
        if args is None:
            args = {}
        elif not isinstance(args, dict):
            raise TaskError(TaskError.INVALID_ARGUMENT, 'Monitor arguments must be an object')

        unknown = [k for k in args if k not in _MONITOR_ARGS]
        if unknown:
            first = unknown[0]
            expected = _MONITOR_ARG_HINTS.get(first)
            hint = f': use {expected!r}' if expected else ''
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'Unknown monitor argument {first!r}{hint}',
                field=first,
            )

        # The token slot (a control id or an address), if the subscription is task-addressed
        token = self.get_token_slot(request)

        # Get the project_id/source/pipeId if specified. Optional teamId
        # selects the team scope (that team's deploy run). Absent teamId is
        # the caller's OWN runs, where optional runKind picks the continuum:
        # absent/'dev' = the caller's sent pipelines, 'deploy' = the
        # caller's personal @me deploy runs — the ONE case teamId-presence
        # cannot express.
        project_id = args.get('projectId', None)
        source = args.get('source', None)
        pipe_id = args.get('pipeId', None)
        team_id = str(args.get('teamId') or '')
        run_kind = args.get('runKind') or ''
        # The pinned version of a pinned run (plan 3.2), or absent
        raw_version = args.get('version')
        if raw_version is not None and (
            isinstance(raw_version, bool) or not isinstance(raw_version, int) or raw_version < 1
        ):
            raise ValueError('version must be a positive integer, or omitted')
        version = raw_version
        # The retired team option names no team here: ignored, the caller's own run would answer for it
        refuse_team_option(args)

        # A deployment row's audience passed back unchanged (plan 2.5): a
        # team's deploy run, the org's (its admins watch it, plan 8.3), or
        # the caller's own personal one
        org_id = ''
        if team_id.startswith(('@', '=')):
            audience = parse_audience(team_id)
            if audience.kind == 'org':
                org_id, team_id, run_kind = audience.id, '', 'deploy'
            else:
                team_id, run_kind = deploy_scope_of(team_id, str(self._account_info.userId or ''))

        def parse_bitmask(value: Any, field: str) -> int:
            """Read an integer bitmask: an int, a whole-number float, or a string of ASCII digits."""

            def refuse(message: str) -> TaskError:
                return TaskError(TaskError.INVALID_ARGUMENT, message, field=field)

            if isinstance(value, bool):
                raise refuse(f'{field} must not be a boolean')
            if isinstance(value, int):
                return value
            if isinstance(value, float):
                if math.isfinite(value) and value.is_integer():
                    return int(value)
                raise refuse(f'{field} must be a whole-number bitmask, got {value!r}')
            if isinstance(value, str) and value.isascii() and value.isdigit():
                return int(value)
            if field == 'types':
                raise refuse('types must be a list of EVENT_TYPE names or an integer bitmask')
            raise refuse(f'{field} must be an integer bitmask')

        # Determine the desired event subscription level
        types = args.get('types', None)

        # Handle string array, integer bitmask, and legacy listenType formats
        bitmask_field = 'types'
        if types is not None:
            if isinstance(types, list):
                bitmask_value = strings_to_bitmask(types)
            else:
                bitmask_value = parse_bitmask(types, 'types')
        elif args.get('listenType', None) is not None:
            # Fallback to legacy listenType
            bitmask_field = 'listenType'
            bitmask_value = parse_bitmask(args['listenType'], 'listenType')
        else:
            bitmask_value = 0

        if bitmask_value < 0 or (bitmask_value & ~all_valid_bits) != 0:
            raise TaskError(
                TaskError.INVALID_ARGUMENT,
                f'Invalid event type bitmask {bitmask_value}; valid names are: {valid_event_names}',
                field=bitmask_field,
            )

        # Create EVENT_TYPE enum from the validated bitmask
        event_type = EVENT_TYPE(bitmask_value)

        # Update the subscription registry. A refusal for want of permission
        # (the OPS and DASHBOARD bits, a team or the org the caller may not
        # watch, and every permission refusal of the resolver: no such
        # control, not the caller's, a missing task.monitor, outside a scoped
        # key's endpoints) carries TASK_PERMISSION_DENIED (F67). A session
        # that changed while the handler awaited keeps its own refusal: that
        # one is passing, and the client's next login asks again
        try:
            await self.set_monitor(
                token=token,
                project_id=project_id,
                source=source,
                pipe_id=pipe_id,
                type=event_type,
                team_id=team_id,
                run_kind=run_kind,
                org_id=org_id,
                version=version,
            )
        except PermissionError as exc:
            if isinstance(exc, (SessionChanged, TaskError)):
                raise
            raise TaskPermissionDenied(str(exc)) from exc

        # Acknowledge successful subscription setup
        return self.build_response(request)
